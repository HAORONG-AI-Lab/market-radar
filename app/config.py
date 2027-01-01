from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


class ConfigError(ValueError):
    """Raised when config.yaml cannot be loaded or fails validation."""


def _normalize_db_url(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://") :]
    return raw


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    database_url: str
    sqlite_path: str
    admin_api_key: str
    port: int
    request_timeout_seconds: float
    config_path: str
    disable_scheduler: bool
    check_interval_seconds: int | None
    webhook_url: str
    webhook_secret: str
    webhook_signature_header: str
    webhook_auth_header: str
    webhook_auth_value: str

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql://")


def _load_dotenv() -> None:
    """Load .env when present. Existing environment variables win."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(override=False)


def load_settings() -> Settings:
    _load_dotenv()
    db_url = _normalize_db_url(os.getenv("DATABASE_URL", ""))
    interval_raw = os.getenv("CHECK_INTERVAL_SECONDS", "").strip()
    interval: int | None
    if interval_raw:
        try:
            interval = max(15, int(interval_raw))
        except ValueError:
            interval = None
    else:
        interval = None
    try:
        port = int(os.getenv("PORT", "8000"))
    except ValueError:
        port = 8000
    try:
        timeout = max(3.0, float(os.getenv("REQUEST_TIMEOUT_SECONDS", "12")))
    except ValueError:
        timeout = 12.0
    return Settings(
        database_url=db_url,
        sqlite_path=os.getenv("SQLITE_PATH", "data/market-radar.db").strip() or "data/market-radar.db",
        admin_api_key=os.getenv("ADMIN_API_KEY", "").strip(),
        port=port,
        request_timeout_seconds=timeout,
        config_path=os.getenv("CONFIG_PATH", "").strip(),
        disable_scheduler=_env_bool("DISABLE_SCHEDULER", False),
        check_interval_seconds=interval,
        webhook_url=os.getenv("WEBHOOK_URL", "").strip(),
        webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
        webhook_signature_header=os.getenv("WEBHOOK_SIGNATURE_HEADER", "").strip(),
        webhook_auth_header=os.getenv("WEBHOOK_AUTH_HEADER", "").strip(),
        webhook_auth_value=os.getenv("WEBHOOK_AUTH_VALUE", "").strip(),
    )


def get_settings() -> Settings:
    return load_settings()


class SymbolSpec(BaseModel):
    symbol: str
    currency: str = "USD"

    @field_validator("symbol")
    @classmethod
    def _symbol(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("symbol must not be empty")
        return cleaned

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        cleaned = value.strip().upper()
        return cleaned or "USD"


class Thresholds(BaseModel):
    pct_change_1d: float = 1.8
    pct_change_5d: float = 3.5
    pct_change_10d: float = 6.0
    consecutive_up_days: int = 4
    rsi_14: float = 70.0
    volume_ratio_20d: float = 1.5
    pct_above_sma20: float = 2.5
    near_52w_high_pct: float = 1.5
    near_20d_high_pct: float = 0.5


class PanicDrop(BaseModel):
    enabled: bool = False
    pct_change_1d: float = -3.0
    # Extreme one-day drop that can fire alone. Defaults to 1.5× pct_change_1d.
    crash_1d: float | None = None
    pct_change_5d: float = -6.0
    pct_change_10d: float = -9.0
    consecutive_down_days: int = 4
    rsi_14: float = 30.0
    volume_ratio_20d: float = 1.6
    pct_below_sma20: float = 3.0
    drawdown_20d_pct: float = 6.0

    @field_validator("pct_change_1d", "pct_change_5d", "pct_change_10d")
    @classmethod
    def _drop_pct(cls, value: float) -> float:
        if value >= 0:
            raise ValueError("panic_drop percent-change thresholds must be negative")
        return value

    @field_validator("crash_1d")
    @classmethod
    def _crash(cls, value: float | None) -> float | None:
        if value is not None and value >= 0:
            raise ValueError("panic_drop.crash_1d must be negative")
        return value

    @field_validator("rsi_14")
    @classmethod
    def _rsi(cls, value: float) -> float:
        if value <= 0 or value >= 50:
            raise ValueError("panic_drop.rsi_14 must be between 0 and 50")
        return value

    @field_validator("volume_ratio_20d", "pct_below_sma20", "drawdown_20d_pct")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("panic_drop volume, SMA stretch, and drawdown thresholds must be > 0")
        return value

    @field_validator("consecutive_down_days")
    @classmethod
    def _down_days(cls, value: int) -> int:
        if value < 1:
            raise ValueError("panic_drop.consecutive_down_days must be >= 1")
        return value

    @model_validator(mode="after")
    def _crash_default(self) -> PanicDrop:
        crash = self.crash_1d if self.crash_1d is not None else round(self.pct_change_1d * 1.5, 4)
        if crash > self.pct_change_1d:
            raise ValueError("panic_drop.crash_1d must be at least as severe as pct_change_1d")
        self.crash_1d = crash
        return self


class GroupConfig(BaseModel):
    description: str = ""
    market_hours_only: bool = True
    symbols: list[SymbolSpec] = Field(min_length=1)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    panic_drop: PanicDrop = Field(default_factory=PanicDrop)


class MarketHoursConfig(BaseModel):
    timezone: str = ""
    start: str = "09:30"
    end: str = "16:00"
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, value: str) -> str:
        parse_hhmm(value)
        return value.strip()

    @field_validator("days")
    @classmethod
    def _days(cls, value: list[int]) -> list[int]:
        if not value:
            raise ValueError("market_hours.days must list at least one weekday")
        for day in value:
            if day < 0 or day > 6:
                raise ValueError("market_hours.days entries must be 0 (Monday) through 6 (Sunday)")
        return value

    @model_validator(mode="after")
    def _order(self) -> MarketHoursConfig:
        if parse_hhmm(self.start) >= parse_hhmm(self.end):
            raise ValueError("market_hours.start must be earlier than market_hours.end")
        return self


class ScanConfig(BaseModel):
    interval_seconds: int = 300
    cooldown_hours: float = 24.0
    step_up_pct: float = 3.0
    # Buy-side stays quieter than the sell-side 24h / 3% defaults.
    panic_cooldown_hours: float = 120.0
    step_down_pct: float = 5.0
    max_wakes_per_day: int = 5

    @field_validator("interval_seconds")
    @classmethod
    def _interval(cls, value: int) -> int:
        if value < 15:
            raise ValueError("scan.interval_seconds must be >= 15")
        return value

    @field_validator("cooldown_hours", "step_up_pct", "panic_cooldown_hours", "step_down_pct")
    @classmethod
    def _non_negative(cls, value: float) -> float:
        if value < 0:
            raise ValueError("cooldown hours and step percents must be >= 0")
        return value

    @field_validator("max_wakes_per_day")
    @classmethod
    def _cap(cls, value: int) -> int:
        if value < 0:
            raise ValueError("max_wakes_per_day must be >= 0 (0 means unlimited)")
        return value


class WebhookFileConfig(BaseModel):
    url: str = ""
    signature_header: str = "X-Webhook-Signature"
    auth_header: str = ""
    timeout_seconds: float = 12.0
    max_retries: int = 3
    retry_backoff_seconds: float = 0.5

    @field_validator("max_retries")
    @classmethod
    def _retries(cls, value: int) -> int:
        if value < 1:
            raise ValueError("webhook.max_retries must be >= 1")
        return value


class RadarConfig(BaseModel):
    timezone: str = "America/Toronto"
    market_hours: MarketHoursConfig = Field(default_factory=MarketHoursConfig)
    scan: ScanConfig = Field(default_factory=ScanConfig)
    webhook: WebhookFileConfig = Field(default_factory=WebhookFileConfig)
    groups: dict[str, GroupConfig]

    @field_validator("groups")
    @classmethod
    def _groups(cls, value: dict[str, GroupConfig]) -> dict[str, GroupConfig]:
        if not value:
            raise ValueError("config must define at least one group")
        seen: dict[str, str] = {}
        for name, group in value.items():
            if not name.strip():
                raise ValueError("group names must not be empty")
            for spec in group.symbols:
                if spec.symbol in seen:
                    raise ValueError(
                        f"symbol {spec.symbol} is listed in both {seen[spec.symbol]} and {name}"
                    )
                seen[spec.symbol] = name
        return value

    @property
    def market_timezone(self) -> str:
        return self.market_hours.timezone.strip() or self.timezone


@dataclass(frozen=True)
class WebhookSettings:
    url: str
    secret: str
    signature_header: str
    auth_header: str
    auth_value: str
    timeout_seconds: float
    max_retries: int
    retry_backoff_seconds: float


def parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"expected HH:MM, got {value!r}")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise ValueError(f"expected HH:MM, got {value!r}") from exc
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ValueError(f"expected HH:MM, got {value!r}")
    return time(hour, minute)


def resolve_config_path() -> Path:
    settings = get_settings()
    if settings.config_path:
        explicit = Path(settings.config_path)
        if explicit.exists():
            return explicit
        example = Path("config.example.yaml")
        if explicit.name == "config.yaml" and example.exists():
            return example
        return explicit
    local = Path("config.yaml")
    if local.exists():
        return local
    return Path("config.example.yaml")


_cache: tuple[str, float, RadarConfig] | None = None


def clear_config_cache() -> None:
    global _cache
    _cache = None


def load_radar_config(path: Path | None = None) -> RadarConfig:
    global _cache
    target = path or resolve_config_path()
    if not target.exists():
        raise ConfigError(f"config file not found: {target}")
    mtime = target.stat().st_mtime
    key = str(target.resolve())
    if _cache and _cache[0] == key and _cache[1] == mtime:
        return _cache[2]
    try:
        raw: Any = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"config root in {target} must be a mapping")
    try:
        cfg = RadarConfig.model_validate(raw)
    except Exception as exc:
        raise ConfigError(f"invalid config in {target}: {exc}") from exc
    _cache = (key, mtime, cfg)
    return cfg


def resolve_webhook(cfg: RadarConfig) -> WebhookSettings:
    settings = get_settings()
    header = settings.webhook_signature_header or cfg.webhook.signature_header or "X-Webhook-Signature"
    auth_header = settings.webhook_auth_header or cfg.webhook.auth_header
    return WebhookSettings(
        url=settings.webhook_url or cfg.webhook.url.strip(),
        secret=settings.webhook_secret,
        signature_header=header,
        auth_header=auth_header,
        auth_value=settings.webhook_auth_value,
        timeout_seconds=max(3.0, float(cfg.webhook.timeout_seconds)),
        max_retries=cfg.webhook.max_retries,
        retry_backoff_seconds=max(0.0, float(cfg.webhook.retry_backoff_seconds)),
    )


def resolve_interval(cfg: RadarConfig) -> int:
    env_interval = get_settings().check_interval_seconds
    if env_interval is not None:
        return env_interval
    return max(15, cfg.scan.interval_seconds)
