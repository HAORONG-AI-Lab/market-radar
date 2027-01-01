from fastapi.testclient import TestClient


def test_app_starts_and_serves_radar_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("CONFIG_PATH", "config.example.yaml")
    monkeypatch.setenv("DISABLE_SCHEDULER", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("WEBHOOK_URL", raising=False)
    monkeypatch.delenv("ADMIN_API_KEY", raising=False)

    from app.main import app

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok"
        assert body["service"] == "market-radar"

        page = client.get("/")
        assert page.status_code == 200
        assert "Market Radar" in page.text

        groups = client.get("/api/groups")
        assert groups.status_code == 200
        names = [g["name"] for g in groups.json()]
        assert names == ["broad_etf", "growth_stock", "crypto", "crypto_equity"]

        overview = client.get("/api/overview")
        assert overview.status_code == 200
        assert overview.json()["webhook_configured"] is False

        dry = client.post("/api/test-webhook", json={"dry_run": True})
        assert dry.status_code == 200
        payload = dry.json()["payload"]
        assert payload["source"] == "market-radar"
        assert payload["event_type"] == "webhook_test"
        assert payload["signals"][0]["symbol"] == "TEST"

        missing = client.post("/api/test-webhook", json={"dry_run": False})
        assert missing.status_code == 200
        assert missing.json()["delivered"] is False
        assert missing.json()["status"] == "webhook URL not configured"
