from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]  # repo root


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / "backend" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_path: str = str(BASE_DIR / "data" / "tracker.db")
    evidence_root: str = str(BASE_DIR / "data" / "evidence")

    # Daily backup of the database and evidence PDFs. BACKUP_DIR should be on
    # a different disk or volume from data/ in production; BACKUP_REMOTE is an
    # optional rclone target (e.g. "r2:tracker-backup") for an off-site copy.
    enable_backup: bool = False
    backup_dir: str = str(BASE_DIR / "backups")
    backup_remote: str = ""
    backup_keep_days: int = 14
    backup_hour: int = 21
    backup_minute: int = 0
    timezone: str = "Australia/Sydney"

    # data sources — the markitdigital gateway is what asx.com.au itself uses;
    # the access token below is the public one embedded in the ASX website.
    asx_api_base: str = "https://asx.api.markitdigital.com/asx-research/1.0"
    asx_access_token: str = "83ff96335c2d45a094df02a206a39ff4"
    announcement_source: str = "asx_json"
    announcement_fetch_count: int = 20
    request_delay_min: float = 1.5
    request_delay_max: float = 3.0
    request_max_retries: int = 3
    ohlcv_backfill_days: int = 500
    price_sources: str = "yfinance"
    eodhd_api_token: SecretStr = SecretStr("")
    price_csv_dir: str = str(BASE_DIR / "data" / "prices")

    @field_validator("price_sources")
    @classmethod
    def validate_price_sources(cls, value: str) -> str:
        sources = [s.strip().lower() for s in value.split(",")]
        if len(set(sources)) != len(sources) or not set(sources) <= {"yfinance", "csv", "eodhd"}:
            raise ValueError("PRICE_SOURCES must list distinct values from yfinance,csv,eodhd")
        return ",".join(sources)

    # scheduler (Australia/Sydney, after ASX 16:00 close)
    enable_startup_refresh: bool = False
    enable_scheduler: bool = False
    schedule_hour: int = 18
    schedule_minute: int = 30

    # notifications
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # Telegram alert when a scheduled or CLI run fails, or ASX blocks the
    # announcement API. Uses the Telegram bot and chat above.
    enable_failure_alerts: bool = True
    alert_repeat_hours: int = 6
    email_smtp_host: str = ""
    email_smtp_port: int = 587
    email_smtp_username: str = ""
    email_smtp_password: str = ""
    email_from: str = ""
    email_to: str = ""
    email_use_tls: bool = True

    # Browser origins allowed to call the API, comma separated. Add the
    # deployed frontend URL here (e.g. https://tracker.example.com).
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # AI analysis layer. Defaults are intentionally cost-safe: no paid model
    # request is made unless AI_ANALYZER=claude, ANTHROPIC_API_KEY is present,
    # and AI_ANALYZER_ALLOW_PAID_CALLS=true. rules_fulltext is the default
    # because it costs nothing — it reads drill intercepts out of the stored
    # text with regexes and ranks them against the company's own history — and
    # leaving it off meant the resource sub-score sat at its neutral 50 for
    # every stock, which reads as a measurement rather than as its absence.
    ai_analyzer: str = "rules_fulltext"
    ai_analyzer_allow_paid_calls: bool = False
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-3-5-haiku-latest"
    anthropic_max_tokens: int = 400

    # P06 Trader Agent (OpenAI). Same cost-safe stance as above: nothing is
    # sent unless the key is set, LLM_ALLOW_PAID_CALLS=true, and the "llm"
    # app_config block is enabled with a model and its prices filled in.
    openai_api_key: str = ""
    llm_allow_paid_calls: bool = False

    # Required for /api/admin/* and /api/config*. Clients may send it as
    # Authorization: Bearer or X-Admin-Token.
    admin_api_token: str = ""

    # Whole-site access: HTTP Basic auth on every /api route except
    # /api/health. Empty SITE_PASSWORD turns it off (local development).
    site_username: str = "tracker"
    site_password: str = ""


settings = Settings()


def cors_origin_list() -> list[str]:
    """Split CORS_ORIGINS into a clean list; a wildcard is refused because
    the API sends credentials."""
    origins = [o.strip().rstrip("/") for o in settings.cors_origins.split(",")]
    return [o for o in origins if o and o != "*"]


def market_tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)
