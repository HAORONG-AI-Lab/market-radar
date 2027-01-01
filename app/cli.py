from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from app import db
from app.config import ConfigError, load_radar_config, resolve_webhook
from app.scanner import run_scan
from app.webhook import sample_test_payload, send_webhook


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="market-radar",
        description="Scan for emotional rallies or panic drops and optionally wake a webhook.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Run one scan cycle")
    scan.add_argument(
        "--now",
        action="store_true",
        help="Ignore the market-hours gate (cooldown and daily cap still apply)",
    )
    scan.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the webhook payload without sending or writing cooldown state",
    )

    test = sub.add_parser("test-webhook", help="POST a synthetic payload to the configured webhook")
    test.add_argument("--dry-run", action="store_true", help="Print the payload and do not send")
    test.add_argument(
        "--as-rally",
        action="store_true",
        help="Use event_type emotional_rally_batch instead of webhook_test",
    )
    return parser


async def _scan(now: bool, dry_run: bool) -> int:
    db.init_db()
    result = await run_scan(force=now, dry_run=dry_run)
    printable = {k: v for k, v in result.items() if k != "payload"}
    print(json.dumps(printable, indent=2), file=sys.stderr)
    if result.get("payload"):
        print(json.dumps(result["payload"], indent=2, sort_keys=True))
    return 0


async def _test_webhook(dry_run: bool, as_rally: bool) -> int:
    cfg = load_radar_config()
    payload = sample_test_payload(as_rally=as_rally)
    if dry_run:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    db.init_db()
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
    print(json.dumps({"delivered": result.delivered, "status": result.status, "attempts": result.attempts}, indent=2))
    return 0 if result.delivered else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "scan":
            return asyncio.run(_scan(args.now, args.dry_run))
        if args.command == "test-webhook":
            return asyncio.run(_test_webhook(args.dry_run, args.as_rally))
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
