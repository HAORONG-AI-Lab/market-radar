from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import get_settings


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _p() -> str:
    return "%s" if get_settings().is_postgres else "?"


@contextmanager
def get_conn() -> Iterator[Any]:
    settings = get_settings()
    if settings.is_postgres:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(settings.database_url, row_factory=dict_row, autocommit=False)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        path = Path(settings.sqlite_path)
        if path.parent and str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3_connect(settings.sqlite_path)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def sqlite3_connect(path: str) -> Any:
    import sqlite3

    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _rows(rows: list[Any]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def _row(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _flag(value: Any) -> bool:
    return bool(value)


def _column_names(cur, table: str, postgres: bool) -> set[str]:
    if postgres:
        cur.execute(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_name = %s
            """,
            (table,),
        )
        return {str(row["column_name"] if isinstance(row, dict) else row[0]) for row in cur.fetchall()}
    cur.execute(f"PRAGMA table_info({table})")
    names = set()
    for row in cur.fetchall():
        names.add(str(row["name"] if isinstance(row, dict) or hasattr(row, "keys") else row[1]))
    return names


def _migrate_schema(cur, postgres: bool) -> None:
    """Add buy-side columns and a per-side cooldown key on existing databases."""
    snap_cols = _column_names(cur, "symbol_snapshots", postgres)
    if "side" not in snap_cols:
        cur.execute("ALTER TABLE symbol_snapshots ADD COLUMN side TEXT NOT NULL DEFAULT 'none'")
    if "panic_score" not in snap_cols:
        cur.execute("ALTER TABLE symbol_snapshots ADD COLUMN panic_score DOUBLE PRECISION")

    cool_cols = _column_names(cur, "symbol_cooldowns", postgres)
    if "side" in cool_cols:
        return
    cur.execute(
        """
        CREATE TABLE symbol_cooldowns_v2 (
            symbol TEXT NOT NULL,
            side TEXT NOT NULL DEFAULT 'rally',
            last_alert_price DOUBLE PRECISION NOT NULL,
            last_alert_at TEXT NOT NULL,
            last_alert_id TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (symbol, side)
        )
        """
    )
    cur.execute(
        """
        INSERT INTO symbol_cooldowns_v2 (symbol, side, last_alert_price, last_alert_at, last_alert_id)
        SELECT symbol, 'rally', last_alert_price, last_alert_at, last_alert_id
        FROM symbol_cooldowns
        """
    )
    cur.execute("DROP TABLE symbol_cooldowns")
    cur.execute("ALTER TABLE symbol_cooldowns_v2 RENAME TO symbol_cooldowns")


def init_db() -> None:
    settings = get_settings()
    id_col = "SERIAL PRIMARY KEY" if settings.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS symbol_snapshots (
                symbol TEXT PRIMARY KEY,
                group_name TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'USD',
                price DOUBLE PRECISION,
                pct_change_1d DOUBLE PRECISION,
                pct_change_5d DOUBLE PRECISION,
                pct_change_10d DOUBLE PRECISION,
                consecutive_up_days INTEGER,
                rsi_14 DOUBLE PRECISION,
                volume_ratio_20d DOUBLE PRECISION,
                pct_from_52w_high DOUBLE PRECISION,
                pct_from_20d_high DOUBLE PRECISION,
                pct_above_sma20 DOUBLE PRECISION,
                above_upper_band INTEGER NOT NULL DEFAULT 0,
                overheat_score DOUBLE PRECISION,
                panic_score DOUBLE PRECISION,
                triggered INTEGER NOT NULL DEFAULT 0,
                triggered_rules TEXT NOT NULL DEFAULT '[]',
                side TEXT NOT NULL DEFAULT 'none',
                status TEXT NOT NULL DEFAULT 'pending',
                suppress_reason TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                scanned_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS symbol_cooldowns (
                symbol TEXT NOT NULL,
                side TEXT NOT NULL DEFAULT 'rally',
                last_alert_price DOUBLE PRECISION NOT NULL,
                last_alert_at TEXT NOT NULL,
                last_alert_id TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (symbol, side)
            )
            """
        )
        _migrate_schema(cur, settings.is_postgres)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS webhook_deliveries (
                id {id_col},
                alert_id TEXT NOT NULL UNIQUE,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                signal_count INTEGER NOT NULL DEFAULT 0,
                delivered INTEGER NOT NULL DEFAULT 0,
                counts_as_wake INTEGER NOT NULL DEFAULT 0,
                delivery_status TEXT NOT NULL DEFAULT '',
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS scan_cycles (
                id {id_col},
                ran_at TEXT NOT NULL,
                checked INTEGER NOT NULL,
                triggered INTEGER NOT NULL,
                sent INTEGER NOT NULL,
                suppressed INTEGER NOT NULL,
                skipped_closed INTEGER NOT NULL,
                errors INTEGER NOT NULL,
                delivery_status TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT ''
            )
            """
        )


def save_snapshot(row: dict[str, Any]) -> None:
    rules = row.get("triggered_rules") or []
    if not isinstance(rules, str):
        rules = json.dumps(rules)
    values = (
        row["symbol"],
        row["group_name"],
        row.get("currency") or "USD",
        row.get("price"),
        row.get("pct_change_1d"),
        row.get("pct_change_5d"),
        row.get("pct_change_10d"),
        row.get("consecutive_up_days"),
        row.get("rsi_14"),
        row.get("volume_ratio_20d"),
        row.get("pct_from_52w_high"),
        row.get("pct_from_20d_high"),
        row.get("pct_above_sma20"),
        1 if row.get("above_upper_band") else 0,
        row.get("overheat_score"),
        row.get("panic_score"),
        1 if row.get("triggered") else 0,
        rules,
        row.get("side") or "none",
        row.get("status") or "ok",
        row.get("suppress_reason") or "",
        row.get("last_error") or "",
        row.get("scanned_at") or utcnow_iso(),
    )
    placeholders = ", ".join([_p()] * 23)
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            INSERT INTO symbol_snapshots (
                symbol, group_name, currency, price, pct_change_1d, pct_change_5d, pct_change_10d,
                consecutive_up_days, rsi_14, volume_ratio_20d, pct_from_52w_high, pct_from_20d_high,
                pct_above_sma20, above_upper_band, overheat_score, panic_score, triggered, triggered_rules,
                side, status, suppress_reason, last_error, scanned_at
            ) VALUES ({placeholders})
            ON CONFLICT(symbol) DO UPDATE SET
                group_name = excluded.group_name,
                currency = excluded.currency,
                price = excluded.price,
                pct_change_1d = excluded.pct_change_1d,
                pct_change_5d = excluded.pct_change_5d,
                pct_change_10d = excluded.pct_change_10d,
                consecutive_up_days = excluded.consecutive_up_days,
                rsi_14 = excluded.rsi_14,
                volume_ratio_20d = excluded.volume_ratio_20d,
                pct_from_52w_high = excluded.pct_from_52w_high,
                pct_from_20d_high = excluded.pct_from_20d_high,
                pct_above_sma20 = excluded.pct_above_sma20,
                above_upper_band = excluded.above_upper_band,
                overheat_score = excluded.overheat_score,
                panic_score = excluded.panic_score,
                triggered = excluded.triggered,
                triggered_rules = excluded.triggered_rules,
                side = excluded.side,
                status = excluded.status,
                suppress_reason = excluded.suppress_reason,
                last_error = excluded.last_error,
                scanned_at = excluded.scanned_at
            """,
            values,
        )


def mark_market_closed(symbol: str, group_name: str, currency: str, scanned_at: str) -> None:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT symbol FROM symbol_snapshots WHERE symbol = {_p()}", (symbol,))
        existing = cur.fetchone()
        if existing:
            cur.execute(
                f"""
                UPDATE symbol_snapshots
                SET group_name = {_p()}, currency = {_p()}, status = {_p()},
                    triggered = 0, suppress_reason = '', last_error = '', scanned_at = {_p()}
                WHERE symbol = {_p()}
                """,
                (group_name, currency, "market_closed", scanned_at, symbol),
            )
            return
        cur.execute(
            f"""
            INSERT INTO symbol_snapshots (
                symbol, group_name, currency, status, triggered, triggered_rules,
                suppress_reason, last_error, scanned_at
            ) VALUES ({_p()}, {_p()}, {_p()}, {_p()}, 0, '[]', '', '', {_p()})
            """,
            (symbol, group_name, currency, "market_closed", scanned_at),
        )


def set_suppress_reason(symbol: str, reason: str) -> None:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE symbol_snapshots SET suppress_reason = {_p()} WHERE symbol = {_p()}",
            (reason, symbol),
        )


def list_snapshots() -> list[dict[str, Any]]:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT * FROM symbol_snapshots
            ORDER BY overheat_score IS NULL, overheat_score DESC, symbol ASC
            """
        )
        rows = _rows(cur.fetchall())
    for row in rows:
        row["triggered"] = _flag(row.get("triggered"))
        row["above_upper_band"] = _flag(row.get("above_upper_band"))
        try:
            row["triggered_rules"] = json.loads(row.get("triggered_rules") or "[]")
        except json.JSONDecodeError:
            row["triggered_rules"] = []
    return rows


def get_cooldown(symbol: str, side: str = "rally") -> dict[str, Any] | None:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT * FROM symbol_cooldowns WHERE symbol = {_p()} AND side = {_p()}",
            (symbol, side),
        )
        return _row(cur.fetchone())


def list_cooldowns() -> list[dict[str, Any]]:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM symbol_cooldowns ORDER BY last_alert_at DESC")
        return _rows(cur.fetchall())


def set_cooldown(symbol: str, price: float, alerted_at: str, alert_id: str, side: str = "rally") -> None:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            INSERT INTO symbol_cooldowns (symbol, side, last_alert_price, last_alert_at, last_alert_id)
            VALUES ({_p()}, {_p()}, {_p()}, {_p()}, {_p()})
            ON CONFLICT(symbol, side) DO UPDATE SET
                last_alert_price = excluded.last_alert_price,
                last_alert_at = excluded.last_alert_at,
                last_alert_id = excluded.last_alert_id
            """,
            (symbol, side, price, alerted_at, alert_id),
        )


def count_wakes(start_iso: str, end_iso: str) -> int:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT COUNT(*) AS cnt FROM webhook_deliveries
            WHERE counts_as_wake = 1 AND created_at >= {_p()} AND created_at < {_p()}
            """,
            (start_iso, end_iso),
        )
        row = _row(cur.fetchone())
        return int(row["cnt"]) if row else 0


def record_delivery(
    *,
    alert_id: str,
    event_type: str,
    summary: str,
    payload: dict[str, Any],
    signal_count: int,
    delivered: bool,
    counts_as_wake: bool,
    delivery_status: str,
    attempts: int,
    created_at: str,
) -> None:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            INSERT INTO webhook_deliveries (
                alert_id, event_type, summary, payload_json, signal_count,
                delivered, counts_as_wake, delivery_status, attempts, created_at
            ) VALUES ({_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()})
            """,
            (
                alert_id,
                event_type,
                summary,
                json.dumps(payload, separators=(",", ":"), sort_keys=True),
                signal_count,
                1 if delivered else 0,
                1 if counts_as_wake else 0,
                delivery_status,
                attempts,
                created_at,
            ),
        )


def upsert_cap_delivery(
    *,
    alert_id: str,
    event_type: str,
    summary: str,
    payload: dict[str, Any],
    signal_count: int,
    created_at: str,
    day_start: str,
) -> None:
    """Keep one daily-cap row per local day instead of one per scan."""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT id FROM webhook_deliveries
            WHERE delivery_status = {_p()} AND created_at >= {_p()}
            ORDER BY id DESC LIMIT 1
            """,
            ("suppressed_daily_cap", day_start),
        )
        existing = _row(cur.fetchone())
        payload_json = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        if existing:
            cur.execute(
                f"""
                UPDATE webhook_deliveries
                SET alert_id = {_p()}, event_type = {_p()}, summary = {_p()},
                    payload_json = {_p()}, signal_count = {_p()}, created_at = {_p()}
                WHERE id = {_p()}
                """,
                (alert_id, event_type, summary, payload_json, signal_count, created_at, existing["id"]),
            )
            return
        cur.execute(
            f"""
            INSERT INTO webhook_deliveries (
                alert_id, event_type, summary, payload_json, signal_count,
                delivered, counts_as_wake, delivery_status, attempts, created_at
            ) VALUES ({_p()}, {_p()}, {_p()}, {_p()}, {_p()}, 0, 0, {_p()}, 0, {_p()})
            """,
            (alert_id, event_type, summary, payload_json, signal_count, "suppressed_daily_cap", created_at),
        )


def list_deliveries(limit: int = 30) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 200))
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM webhook_deliveries ORDER BY id DESC LIMIT {_p()}", (limit,))
        rows = _rows(cur.fetchall())
    for row in rows:
        row["delivered"] = _flag(row.get("delivered"))
        row["counts_as_wake"] = _flag(row.get("counts_as_wake"))
        try:
            row["payload"] = json.loads(row.get("payload_json") or "{}")
        except json.JSONDecodeError:
            row["payload"] = {}
    return rows


def record_cycle(summary: dict[str, Any]) -> None:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            INSERT INTO scan_cycles (
                ran_at, checked, triggered, sent, suppressed, skipped_closed, errors,
                delivery_status, summary
            ) VALUES ({_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()}, {_p()})
            """,
            (
                summary["ran_at"],
                summary["checked"],
                summary["triggered"],
                summary["sent"],
                summary["suppressed"],
                summary["skipped_closed"],
                summary["errors"],
                summary.get("delivery_status") or "",
                summary.get("summary") or "",
            ),
        )


def latest_cycle() -> dict[str, Any] | None:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM scan_cycles ORDER BY id DESC LIMIT 1")
        return _row(cur.fetchone())


def db_health() -> dict[str, Any]:
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS cnt FROM symbol_snapshots")
        snapshots = int(_row(cur.fetchone())["cnt"])
        cur.execute("SELECT COUNT(*) AS cnt FROM webhook_deliveries")
        deliveries = int(_row(cur.fetchone())["cnt"])
        cur.execute("SELECT COUNT(*) AS cnt FROM symbol_cooldowns")
        cooldowns = int(_row(cur.fetchone())["cnt"])
    return {
        "engine": "postgres" if get_settings().is_postgres else "sqlite",
        "snapshots": snapshots,
        "deliveries": deliveries,
        "cooldowns": cooldowns,
    }
