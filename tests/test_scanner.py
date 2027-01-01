import asyncio
from datetime import datetime, timedelta, timezone

from app import db
from app.config import RadarConfig, load_radar_config
from app.models import PriceSeries
from app.scanner import run_scan
from app.webhook import DeliveryResult


def _write_config(path, *, cooldown_hours=24, max_wakes=5, symbols=None, panic=False, panic_cooldown_hours=120):
    symbols = symbols or [("TSLA", "growth_stock", True), ("BTC-USD", "crypto", False)]
    groups: dict[str, list] = {}
    hours = {}
    for symbol, group, gated in symbols:
        groups.setdefault(group, []).append(symbol)
        hours[group] = gated
    lines = [
        "timezone: America/Toronto",
        "market_hours:",
        "  timezone: America/Toronto",
        '  start: "09:30"',
        '  end: "16:00"',
        "  days: [0, 1, 2, 3, 4]",
        "scan:",
        "  interval_seconds: 300",
        f"  cooldown_hours: {cooldown_hours}",
        "  step_up_pct: 3.0",
        f"  panic_cooldown_hours: {panic_cooldown_hours}",
        "  step_down_pct: 5.0",
        f"  max_wakes_per_day: {max_wakes}",
        "webhook:",
        '  url: ""',
        "groups:",
    ]
    for group, syms in groups.items():
        lines.append(f"  {group}:")
        lines.append(f"    market_hours_only: {'true' if hours[group] else 'false'}")
        lines.append("    symbols:")
        for sym in syms:
            lines.append(f"      - symbol: {sym}")
            lines.append("        currency: USD")
        if group == "crypto":
            lines.append("    thresholds:")
            lines.append("      pct_change_1d: 6.0")
        else:
            lines.append("    thresholds:")
            lines.append("      pct_change_1d: 4.0")
            lines.append("      pct_change_5d: 8.0")
        lines.append("    panic_drop:")
        lines.append(f"      enabled: {'true' if panic else 'false'}")
        lines.append("      pct_change_1d: -6.5")
        lines.append("      crash_1d: -10.0")
        lines.append("      pct_change_5d: -11.0")
        lines.append("      pct_change_10d: -16.0")
        lines.append("      rsi_14: 28")
        lines.append("      volume_ratio_20d: 1.8")
        lines.append("      pct_below_sma20: 7.5")
        lines.append("      drawdown_20d_pct: 12.0")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _series(symbol: str, price: float, previous: float = 100.0) -> PriceSeries:
    closes = [100.0] * 24 + [price]
    return PriceSeries(
        symbol=symbol,
        currency="USD",
        closes=closes,
        highs=[c + 0.5 for c in closes],
        lows=[c - 0.5 for c in closes],
        volumes=[1_000_000.0] * 24 + [1_200_000.0],
        previous_close=previous,
        source="fixture",
    )


class Recorder:
    def __init__(self):
        self.payloads: list[dict] = []

    async def __call__(self, payload, settings):
        self.payloads.append(payload)
        return DeliveryResult(True, "HTTP 200", 1, b"{}", {})


def _crash_series(symbol: str, price: float = 88.0, previous: float = 100.0) -> PriceSeries:
    # Grind lower so RSI is oversold, then a capitulation print.
    closes = [120.0 - i * 0.8 for i in range(24)] + [price]
    highs = [c + 0.4 for c in closes]
    volumes = [1_000_000.0] * 24 + [2_400_000.0]
    return PriceSeries(
        symbol=symbol,
        currency="USD",
        closes=closes,
        highs=highs,
        lows=[c - 0.4 for c in closes],
        volumes=volumes,
        previous_close=previous,
        source="fixture",
    )


def _setup(tmp_path, monkeypatch, **cfg_kwargs):
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "radar.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    cfg_path = tmp_path / "config.yaml"
    _write_config(cfg_path, **cfg_kwargs)
    monkeypatch.setenv("CONFIG_PATH", str(cfg_path))
    db.init_db()
    return load_radar_config(cfg_path)


OPEN = datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc)  # Tuesday 10:00 Toronto
SATURDAY = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def test_cycle_batching_sends_one_webhook_for_two_symbols(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch, symbols=[("TSLA", "growth_stock", True), ("AAPL", "growth_stock", True)])
    recorder = Recorder()

    async def fetcher(symbol: str) -> PriceSeries:
        return _series(symbol, 106.0)

    result = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert result["triggered"] == 2
    assert result["sent"] == 1
    assert len(recorder.payloads) == 1
    payload = recorder.payloads[0]
    assert payload["event_type"] == "emotional_rally_batch"
    assert payload["source"] == "market-radar"
    assert {s["symbol"] for s in payload["signals"]} == {"TSLA", "AAPL"}
    assert db.count_wakes(*__import__("app.gates", fromlist=["local_day_bounds"]).local_day_bounds(OPEN, "America/Toronto")) == 1


def test_cooldown_and_step_up_rearm(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch, symbols=[("TSLA", "growth_stock", True)])
    recorder = Recorder()
    prices = iter([105.0, 106.0, 109.0])

    async def fetcher(symbol: str) -> PriceSeries:
        return _series(symbol, next(prices))

    first = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert first["sent"] == 1
    assert recorder.payloads[0]["signals"][0]["price"] == 105.0

    second = asyncio.run(
        run_scan(now=OPEN + timedelta(minutes=30), fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert second["sent"] == 0
    assert second["suppressed"] == 1
    assert len(recorder.payloads) == 1
    snap = {row["symbol"]: row for row in db.list_snapshots()}
    assert snap["TSLA"]["suppress_reason"] == "cooldown"

    # 105 * 1.03 = 108.15, so 109 re-arms even inside the cooldown window.
    third = asyncio.run(
        run_scan(now=OPEN + timedelta(hours=1), fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert third["sent"] == 1
    assert len(recorder.payloads) == 2
    assert recorder.payloads[1]["signals"][0]["price"] == 109.0
    cooldown = db.get_cooldown("TSLA")
    assert cooldown is not None
    assert float(cooldown["last_alert_price"]) == 109.0


def test_daily_wake_cap_blocks_a_second_delivery(tmp_path, monkeypatch):
    cfg = _setup(
        tmp_path,
        monkeypatch,
        cooldown_hours=0,
        max_wakes=1,
        symbols=[("TSLA", "growth_stock", True)],
    )
    recorder = Recorder()

    async def fetcher(symbol: str) -> PriceSeries:
        return _series(symbol, 106.0)

    first = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert first["sent"] == 1
    second = asyncio.run(
        run_scan(now=OPEN + timedelta(minutes=10), fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert second["sent"] == 0
    assert second["delivery_status"] == "suppressed_daily_cap"
    assert len(recorder.payloads) == 1
    snap = {row["symbol"]: row for row in db.list_snapshots()}
    assert snap["TSLA"]["suppress_reason"] == "daily_cap"
    # A later scan the same day updates the cap row rather than sending.
    third = asyncio.run(
        run_scan(now=OPEN + timedelta(minutes=20), fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert third["delivery_status"] == "suppressed_daily_cap"
    assert len(recorder.payloads) == 1
    deliveries = db.list_deliveries()
    cap_rows = [d for d in deliveries if d["delivery_status"] == "suppressed_daily_cap"]
    assert len(cap_rows) == 1


def test_market_hours_skip_equities_but_not_crypto(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch)
    seen: list[str] = []

    async def fetcher(symbol: str) -> PriceSeries:
        seen.append(symbol)
        # Crypto threshold is 6%; a 7% day triggers. Equity would also trigger if scanned.
        return _series(symbol, 107.0)

    recorder = Recorder()
    result = asyncio.run(run_scan(now=SATURDAY, fetcher=fetcher, deliver=recorder, config=cfg))
    assert seen == ["BTC-USD"]
    assert result["skipped_closed"] == 1
    assert result["checked"] == 1
    assert result["sent"] == 1
    assert recorder.payloads[0]["signals"][0]["symbol"] == "BTC-USD"

    seen.clear()
    forced = asyncio.run(run_scan(force=True, now=SATURDAY, fetcher=fetcher, deliver=recorder, config=cfg))
    assert set(seen) == {"TSLA", "BTC-USD"}
    assert forced["skipped_closed"] == 0
    # Both are inside cooldown from... TSLA was not alerted on Saturday's first scan.
    # BTC was alerted, so the forced rescan suppresses BTC and may alert TSLA.
    assert forced["checked"] == 2


def test_dry_run_does_not_send_or_arm_cooldown(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch, symbols=[("TSLA", "growth_stock", True)])
    recorder = Recorder()

    async def fetcher(symbol: str) -> PriceSeries:
        return _series(symbol, 106.0)

    result = asyncio.run(
        run_scan(dry_run=True, now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert result["delivery_status"] == "dry_run"
    assert result["payload"]["signals"][0]["symbol"] == "TSLA"
    assert recorder.payloads == []
    assert db.get_cooldown("TSLA") is None
    assert db.list_deliveries() == []


def test_quiet_symbol_does_not_wake(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch, symbols=[("TSLA", "growth_stock", True)])
    recorder = Recorder()

    async def fetcher(symbol: str) -> PriceSeries:
        # Oscillating closes keep RSI near neutral and the price well below the prior high.
        closes = [100.0 if i % 2 == 0 else 99.0 for i in range(30)]
        closes[-1] = 99.4
        return PriceSeries(
            symbol=symbol,
            currency="USD",
            closes=closes,
            highs=[110.0] * len(closes),
            lows=[98.0] * len(closes),
            volumes=[1_000_000.0] * len(closes),
            previous_close=99.2,
            source="fixture",
        )

    result = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert result["triggered"] == 0
    assert result["sent"] == 0
    assert recorder.payloads == []
    assert result["delivery_status"] == "no signals"


def test_panic_drop_sends_distinct_event_type(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch, panic=True, symbols=[("TSLA", "growth_stock", True)])
    recorder = Recorder()

    async def fetcher(symbol: str) -> PriceSeries:
        return _crash_series(symbol, price=88.0, previous=100.0)

    result = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert result["triggered"] == 1
    assert result["sent"] == 1
    payload = recorder.payloads[0]
    assert payload["event_type"] == "panic_drop_batch"
    assert payload["source"] == "market-radar"
    assert payload["signals"][0]["side"] == "panic"
    assert payload["signals"][0]["symbol"] == "TSLA"
    cooldown = db.get_cooldown("TSLA", "panic")
    assert cooldown is not None
    assert db.get_cooldown("TSLA", "rally") is None


def test_panic_disabled_does_not_wake_on_crash(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch, panic=False, symbols=[("TSLA", "growth_stock", True)])
    recorder = Recorder()

    async def fetcher(symbol: str) -> PriceSeries:
        return _crash_series(symbol, price=88.0, previous=100.0)

    result = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert result["triggered"] == 0
    assert result["sent"] == 0
    assert recorder.payloads == []


def test_panic_step_down_rearms_inside_cooldown(tmp_path, monkeypatch):
    cfg = _setup(
        tmp_path,
        monkeypatch,
        panic=True,
        panic_cooldown_hours=120,
        symbols=[("TSLA", "growth_stock", True)],
    )
    recorder = Recorder()
    prices = iter([88.0, 86.0, 83.0])

    async def fetcher(symbol: str) -> PriceSeries:
        price = next(prices)
        return _crash_series(symbol, price=price, previous=price / 0.88)

    first = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert first["sent"] == 1
    assert recorder.payloads[0]["signals"][0]["price"] == 88.0

    second = asyncio.run(
        run_scan(now=OPEN + timedelta(hours=2), fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert second["sent"] == 0
    assert second["suppressed"] == 1

    # 88 * 0.95 = 83.6, so 83 re-arms even inside the 120h panic cooldown.
    third = asyncio.run(
        run_scan(now=OPEN + timedelta(hours=4), fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert third["sent"] == 1
    assert recorder.payloads[1]["event_type"] == "panic_drop_batch"
    assert recorder.payloads[1]["signals"][0]["price"] == 83.0


def test_rally_cooldown_does_not_block_later_panic(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch, panic=True, symbols=[("TSLA", "growth_stock", True)])
    recorder = Recorder()
    mode = {"crash": False}

    async def fetcher(symbol: str) -> PriceSeries:
        if mode["crash"]:
            return _crash_series(symbol, price=88.0, previous=100.0)
        return _series(symbol, 106.0)

    rally = asyncio.run(run_scan(now=OPEN, fetcher=fetcher, deliver=recorder, config=cfg))
    assert rally["sent"] == 1
    assert recorder.payloads[0]["event_type"] == "emotional_rally_batch"

    mode["crash"] = True
    panic = asyncio.run(
        run_scan(now=OPEN + timedelta(hours=3), fetcher=fetcher, deliver=recorder, config=cfg)
    )
    assert panic["sent"] == 1
    assert recorder.payloads[1]["event_type"] == "panic_drop_batch"
