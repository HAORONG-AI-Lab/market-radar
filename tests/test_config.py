from pathlib import Path

from app.config import load_radar_config


def test_example_config_uses_generic_symbols_and_default_gates():
    cfg = load_radar_config(Path("config.example.yaml"))
    symbols = [spec.symbol for group in cfg.groups.values() for spec in group.symbols]
    assert symbols == ["VOO", "VFV.TO", "TSLA", "AAPL", "BTC-USD", "ETH-USD"]
    assert cfg.groups["broad_etf"].thresholds.pct_change_1d == 1.8
    assert cfg.groups["growth_stock"].thresholds.pct_change_1d == 4.0
    assert cfg.groups["crypto"].thresholds.pct_change_1d == 6.0
    assert cfg.groups["broad_etf"].thresholds.pct_change_5d == 3.5
    assert cfg.groups["growth_stock"].thresholds.pct_change_5d == 8.0
    assert cfg.groups["crypto"].thresholds.pct_change_5d == 12.0
    assert cfg.groups["crypto"].market_hours_only is False
    assert cfg.groups["broad_etf"].market_hours_only is True
    assert all(group.panic_drop.enabled is False for group in cfg.groups.values())
    assert cfg.scan.cooldown_hours == 24
    assert cfg.scan.step_up_pct == 3.0
    assert cfg.scan.max_wakes_per_day == 5
    assert cfg.market_hours.start == "09:30"
    assert cfg.market_hours.end == "16:00"
    assert cfg.webhook.url == ""


def test_example_and_env_files_contain_no_secrets():
    example = Path("config.example.yaml").read_text(encoding="utf-8")
    env = Path(".env.example").read_text(encoding="utf-8")
    blob = example + "\n" + env
    assert "Bearer " not in blob
    assert "account" not in blob.lower()
    gitignore = Path(".gitignore").read_text(encoding="utf-8")
    for entry in ("config.yaml", ".env", "*.db", "*.log", "logs/"):
        assert entry in gitignore


def test_custom_group_loads(tmp_path):
    path = tmp_path / "custom.yaml"
    path.write_text(
        """
timezone: America/Toronto
groups:
  custom_swing:
    market_hours_only: false
    symbols:
      - symbol: MSFT
        currency: USD
    thresholds:
      pct_change_1d: 3.0
""",
        encoding="utf-8",
    )
    cfg = load_radar_config(path)
    assert "custom_swing" in cfg.groups
    assert cfg.groups["custom_swing"].symbols[0].symbol == "MSFT"
    assert cfg.groups["custom_swing"].thresholds.pct_change_1d == 3.0
    # Omitted thresholds fall back to the documented defaults.
    assert cfg.groups["custom_swing"].thresholds.rsi_14 == 70
    assert cfg.groups["custom_swing"].panic_drop.enabled is False
