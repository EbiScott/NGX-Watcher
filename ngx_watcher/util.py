"""Small shared helpers - time handling lives here so every module agrees on
what "today" means.

Convention used across the project:
- machine timestamps (created_at, sent_at, ...) are stored as ISO-8601 UTC;
- trading dates (price bars, ex-dividend dates) are exchange-local calendar
  dates (Africa/Lagos), stored as plain YYYY-MM-DD strings.
"""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

LAGOS = ZoneInfo("Africa/Lagos")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_utc_iso() -> str:
    return now_utc().isoformat(timespec="seconds")


def today_lagos() -> date:
    return datetime.now(LAGOS).date()
