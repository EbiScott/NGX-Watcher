"""Application settings, loaded from environment variables and `.env`.

pydantic-settings gives us typed, validated configuration: every value below
can be overridden by an environment variable of the same name (case
insensitive), or by a line in a local `.env` file. Secrets therefore never
live in code or in git - locally they sit in `.env`, in production they are
GitHub Actions repository secrets injected as env vars.

Note there are no polling-interval settings: cadence now lives in the
GitHub Actions workflow crons (.github/workflows/watch.yml), because each
run is a one-shot batch job, not a resident scheduler.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Mansa Markets ---
    mansa_api_key: str = ""
    mansa_base_url: str = "https://www.mansaapi.com"
    # Free tier allows 100/day; we stop ourselves a little early so a bug can
    # never burn the whole quota. The counter lives in the database, so it is
    # shared across ephemeral CI runners.
    mansa_daily_request_budget: int = 90
    mansa_requests_per_minute: int = 10

    # --- Telegram ---
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""  # optional; normally captured via /start

    # --- Storage ---
    # Turso (libSQL) when the URL is set; otherwise a plain local SQLite file
    # (dev, tests, mock mode). Same SQL either way.
    turso_database_url: str = ""   # libsql://<db>-<org>.turso.io
    turso_auth_token: str = ""
    turso_replica_path: Path = Path("data/replica.db")  # local synced copy
    db_path: Path = Path("data/ngx_watcher.db")         # local-only fallback

    # --- Behaviour ---
    use_mock_data: bool = False
    # Fundamentals barely change day to day, and each symbol costs one API
    # request - so refresh a snapshot only when it is older than this...
    fundamentals_max_age_days: int = 7
    # ...and never spend more than this many requests on fundamentals per run.
    fundamentals_requests_per_cycle: int = 5
    timezone: str = "Africa/Lagos"
    log_level: str = "INFO"
    http_timeout_seconds: float = 20.0

    @property
    def mock_mode(self) -> bool:
        """Run on synthetic data when explicitly asked, or when no key exists."""
        return self.use_mock_data or not self.mansa_api_key
