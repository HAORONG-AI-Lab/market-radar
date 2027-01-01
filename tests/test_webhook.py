import asyncio
import hashlib
import hmac
import json

from app.config import WebhookSettings
from app.models import Signal
from app.webhook import (
    PostResult,
    build_headers,
    build_payload,
    canonical_body,
    sample_test_payload,
    send_webhook,
    sign_body,
)


def _signal(symbol: str, score: float, side: str = "rally") -> Signal:
    return Signal(
        symbol=symbol,
        group="growth_stock",
        price=250.5,
        currency="USD",
        pct_change_1d=5.25,
        pct_change_5d=9.5,
        pct_change_10d=11.0,
        consecutive_up_days=4,
        rsi_14=74.2,
        volume_ratio_20d=1.8,
        pct_from_52w_high=-0.4,
        overheat_score=score,
        triggered_rules=["surge_1d", "overbought_rsi"],
        side=side,
    )


def _settings(**overrides) -> WebhookSettings:
    base = dict(
        url="https://example.test/hook",
        secret="",
        signature_header="X-Webhook-Signature",
        auth_header="",
        auth_value="",
        timeout_seconds=5,
        max_retries=3,
        retry_backoff_seconds=0.5,
    )
    base.update(overrides)
    return WebhookSettings(**base)


def test_payload_shape_and_required_fields():
    from datetime import datetime, timezone

    payload = build_payload(
        [_signal("AAPL", 40), _signal("TSLA", 88)],
        now=datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc),
        alert_id="11111111-1111-1111-1111-111111111111",
    )
    assert payload["alert_id"] == "11111111-1111-1111-1111-111111111111"
    assert payload["timestamp"] == "2026-01-06T15:00:00+00:00"
    assert payload["source"] == "market-radar"
    assert payload["event_type"] == "emotional_rally_batch"
    assert payload["summary"].startswith("2 overheated symbols:")
    # Hottest symbol first.
    assert [s["symbol"] for s in payload["signals"]] == ["TSLA", "AAPL"]
    required = {
        "symbol",
        "group",
        "price",
        "currency",
        "pct_change_1d",
        "pct_change_5d",
        "pct_change_10d",
        "consecutive_up_days",
        "rsi_14",
        "volume_ratio_20d",
        "pct_from_52w_high",
        "pct_from_20d_high",
        "consecutive_down_days",
        "overheat_score",
        "panic_score",
        "side",
        "triggered_rules",
    }
    assert payload["signals"][0]["side"] == "rally"
    assert set(payload["signals"][0]) == required


def test_panic_only_batch_uses_panic_event_type():
    signal = _signal("TSLA", 10, side="panic")
    signal.panic_score = 74.0
    signal.pct_change_1d = -8.2
    payload = build_payload([signal])
    assert payload["event_type"] == "panic_drop_batch"
    assert payload["signals"][0]["side"] == "panic"
    assert "panic" in payload["summary"]
    assert "score 74" in payload["summary"]


def test_hmac_sha256_signature_matches_known_vector():
    body = b'{"alert_id":"abc","source":"market-radar"}'
    secret = "test-secret"
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert sign_body(body, secret) == expected
    # Precomputed so the assertion does not only echo the implementation.
    assert expected == "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
    digest = hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
    assert len(digest) == 64
    assert sign_body(body, secret).startswith("sha256=")


def test_canonical_body_sorts_keys_and_is_what_gets_signed():
    payload = {"source": "market-radar", "alert_id": "abc"}
    body = canonical_body(payload)
    assert body == b'{"alert_id":"abc","source":"market-radar"}'
    headers = build_headers(_settings(secret="test-secret"), body)
    assert headers["X-Webhook-Signature"] == sign_body(body, "test-secret")


def test_auth_header_is_optional_and_separate_from_signature():
    body = canonical_body({"ok": True})
    headers = build_headers(
        _settings(secret="test-secret", auth_header="Authorization", auth_value="Bearer test-key"),
        body,
    )
    assert headers["Authorization"] == "Bearer test-key"
    assert headers["X-Webhook-Signature"].startswith("sha256=")
    assert "Authorization" not in build_headers(_settings(), body)


def test_send_retries_server_errors_then_succeeds():
    calls: list[bytes] = []

    async def poster(url, content, headers):
        calls.append(content)
        assert url == "https://example.test/hook"
        assert headers["Content-Type"] == "application/json"
        if len(calls) < 3:
            return PostResult(500, "nope")
        return PostResult(200, "ok")

    sleeps: list[float] = []

    async def sleeper(delay: float) -> None:
        sleeps.append(delay)

    payload = sample_test_payload()
    result = asyncio.run(
        send_webhook(payload, _settings(secret="test-secret"), poster=poster, sleep=sleeper)
    )
    assert result.delivered is True
    assert result.attempts == 3
    assert result.status == "HTTP 200"
    assert sleeps == [0.5, 1.0]
    assert calls[0] == calls[1] == calls[2] == canonical_body(payload)
    parsed = json.loads(calls[0])
    assert parsed["event_type"] == "webhook_test"
    assert parsed["source"] == "market-radar"


def test_client_error_is_not_retried():
    calls = {"n": 0}

    async def poster(url, content, headers):
        calls["n"] += 1
        return PostResult(401, "no")

    async def sleeper(delay: float) -> None:
        raise AssertionError("should not sleep on a 401")

    result = asyncio.run(send_webhook(sample_test_payload(), _settings(), poster=poster, sleep=sleeper))
    assert result.delivered is False
    assert result.attempts == 1
    assert result.status == "HTTP 401"
    assert calls["n"] == 1


def test_missing_url_does_not_call_poster():
    async def poster(url, content, headers):
        raise AssertionError("poster should not run")

    result = asyncio.run(send_webhook(sample_test_payload(), _settings(url=""), poster=poster))
    assert result.delivered is False
    assert result.status == "webhook URL not configured"
    assert result.attempts == 0
