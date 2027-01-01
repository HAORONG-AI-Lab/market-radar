from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app import __version__, db
from app.config import (
    ConfigError,
    get_settings,
    load_radar_config,
    resolve_config_path,
    resolve_interval,
    resolve_webhook,
)
from app.gates import local_day_bounds, market_is_open
from app.indicators import indicators_from_series
from app.market import fetch_price_series
from app.scanner import run_scan
from app.webhook import sample_test_payload, send_webhook

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("marketradar")

STATIC_DIR = Path(__file__).parent / "static"
_scheduler_task: asyncio.Task[None] | None = None


def _public_groups(cfg) -> list[dict[str, Any]]:
    groups = []
    for name, group in cfg.groups.items():
        groups.append(
            {
                "name": name,
                "description": group.description,
                "market_hours_only": group.market_hours_only,
                "symbols": [spec.symbol for spec in group.symbols],
                "thresholds": group.thresholds.model_dump(),
                "panic_drop_enabled": group.panic_drop.enabled,
                "panic_drop": group.panic_drop.model_dump(),
            }
        )
    return groups


def _wakes_today(cfg) -> int:
    start, end = local_day_bounds(datetime.now(timezone.utc), cfg.market_timezone)
    return db.count_wakes(start, end)


async def _background_loop() -> None:
    await asyncio.sleep(2)
    while True:
        try:
            summary = await run_scan(force=False)
            logger.info(
                "Scan complete: checked=%s triggered=%s sent=%s suppressed=%s closed=%s errors=%s status=%s",
                summary["checked"],
                summary["triggered"],
                summary["sent"],
                summary["suppressed"],
                summary["skipped_closed"],
                summary["errors"],
                summary["delivery_status"],
            )
        except Exception:
            logger.exception("Scan cycle failed")
        try:
            cfg = load_radar_config()
            interval = resolve_interval(cfg)
        except ConfigError:
            interval = 60
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _scheduler_task
    db.init_db()
    path = resolve_config_path()
    try:
        cfg = load_radar_config()
        logger.info(
            "Market Radar v%s initialized (db=%s, config=%s, interval=%ss)",
            __version__,
            "postgres" if get_settings().is_postgres else "sqlite",
            path,
            resolve_interval(cfg),
        )
        if path.name == "config.example.yaml":
            logger.warning("config.yaml not found; scanning the generic symbols in config.example.yaml")
    except ConfigError as exc:
        logger.error("Config error: %s", exc)
        raise
    if not get_settings().disable_scheduler:
        _scheduler_task = asyncio.create_task(_background_loop())
    try:
        yield
    finally:
        if _scheduler_task:
            _scheduler_task.cancel()
            try:
                await _scheduler_task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="Market Radar", version=__version__, lifespan=lifespan)


def require_admin(x_api_key: str | None = Header(default=None)) -> None:
    settings = get_settings()
    if not settings.admin_api_key:
        return
    if x_api_key != settings.admin_api_key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing X-API-Key header")


class TestWebhookRequest(BaseModel):
    as_rally: bool = False
    dry_run: bool = False


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
async def health() -> JSONResponse:
    try:
        cfg = load_radar_config()
        session_open = market_is_open(datetime.now(timezone.utc), cfg.market_hours, cfg.market_timezone)
        wakes = _wakes_today(cfg)
        cap = cfg.scan.max_wakes_per_day
        interval = resolve_interval(cfg)
        config_ok = True
        config_error = ""
    except ConfigError as exc:
        session_open = False
        wakes = 0
        cap = 0
        interval = 0
        config_ok = False
        config_error = str(exc)
    stats = db.db_health()
    cycle = db.latest_cycle()
    return JSONResponse(
        {
            "status": "ok" if config_ok else "degraded",
            "service": "market-radar",
            "version": __version__,
            "database": stats,
            "market_open": session_open,
            "check_interval_seconds": interval,
            "wakes_today": wakes,
            "max_wakes_per_day": cap,
            "last_cycle": cycle,
            "auth_required": bool(get_settings().admin_api_key),
            "config_error": config_error,
        }
    )


@app.get("/api/meta")
async def api_meta() -> dict[str, Any]:
    cfg = load_radar_config()
    webhook = resolve_webhook(cfg)
    return {
        "service": "market-radar",
        "version": __version__,
        "db_engine": "postgres" if get_settings().is_postgres else "sqlite",
        "check_interval_seconds": resolve_interval(cfg),
        "timezone": cfg.market_timezone,
        "market_open": market_is_open(datetime.now(timezone.utc), cfg.market_hours, cfg.market_timezone),
        "market_hours": {
            "start": cfg.market_hours.start,
            "end": cfg.market_hours.end,
            "days": cfg.market_hours.days,
        },
        "wakes_today": _wakes_today(cfg),
        "max_wakes_per_day": cfg.scan.max_wakes_per_day,
        "cooldown_hours": cfg.scan.cooldown_hours,
        "step_up_pct": cfg.scan.step_up_pct,
        "panic_cooldown_hours": cfg.scan.panic_cooldown_hours,
        "step_down_pct": cfg.scan.step_down_pct,
        "webhook_configured": bool(webhook.url),
        "signature_enabled": bool(webhook.secret),
        "auth_header_configured": bool(webhook.auth_header and webhook.auth_value),
        "auth_required": bool(get_settings().admin_api_key),
        "config_path": str(resolve_config_path()),
        "last_cycle": db.latest_cycle(),
    }


@app.get("/api/overview")
async def api_overview() -> dict[str, Any]:
    meta = await api_meta()
    cfg = load_radar_config()
    meta["groups"] = _public_groups(cfg)
    meta["snapshots"] = db.list_snapshots()
    meta["cooldowns"] = db.list_cooldowns()
    return meta


@app.get("/api/groups")
async def api_groups() -> list[dict[str, Any]]:
    return _public_groups(load_radar_config())


@app.get("/api/scans")
async def api_scans() -> list[dict[str, Any]]:
    return db.list_snapshots()


@app.get("/api/cooldowns")
async def api_cooldowns() -> list[dict[str, Any]]:
    return db.list_cooldowns()


@app.get("/api/deliveries")
async def api_deliveries(limit: int = 30) -> list[dict[str, Any]]:
    return db.list_deliveries(limit=limit)


@app.get("/api/quote/{symbol}")
async def api_quote(symbol: str) -> dict[str, Any]:
    try:
        series = await fetch_price_series(symbol)
        indicators = indicators_from_series(series)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "symbol": series.symbol,
        "currency": series.currency,
        "price": indicators.price,
        "pct_change_1d": indicators.pct_change_1d,
        "pct_change_5d": indicators.pct_change_5d,
        "pct_change_10d": indicators.pct_change_10d,
        "consecutive_up_days": indicators.consecutive_up_days,
        "rsi_14": indicators.rsi_14,
        "volume_ratio_20d": indicators.volume_ratio_20d,
        "pct_from_52w_high": indicators.pct_from_52w_high,
        "pct_from_20d_high": indicators.pct_from_20d_high,
        "source": series.source,
    }


@app.post("/api/check-now", dependencies=[Depends(require_admin)])
async def api_check_now() -> dict[str, Any]:
    # Manual scans ignore the market-hours gate so an operator can test outside the session.
    # Cooldown, step-up, and the daily wake cap still apply.
    return await run_scan(force=True)


@app.post("/api/test-webhook", dependencies=[Depends(require_admin)])
async def api_test_webhook(body: TestWebhookRequest | None = None) -> dict[str, Any]:
    req = body or TestWebhookRequest()
    payload = sample_test_payload(as_rally=req.as_rally)
    if req.dry_run:
        return {"delivered": False, "status": "dry_run", "attempts": 0, "payload": payload}
    cfg = load_radar_config()
    webhook = resolve_webhook(cfg)
    result = await send_webhook(payload, webhook)
    db.record_delivery(
        alert_id=payload["alert_id"],
        event_type=payload["event_type"],
        summary=payload["summary"],
        payload=payload,
        signal_count=len(payload["signals"]),
        delivered=result.delivered,
        counts_as_wake=False,
        delivery_status=result.status,
        attempts=result.attempts,
        created_at=db.utcnow_iso(),
    )
    return {
        "delivered": result.delivered,
        "status": result.status,
        "attempts": result.attempts,
        "payload": payload,
    }
