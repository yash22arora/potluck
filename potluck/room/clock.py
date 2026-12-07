"""What "tonight" means.

A room is one group's evening. An evening does not end at midnight: the
argument about who is paying for the 11:40pm biryani happens at 12:15am and
belongs to the night it started in. So a night runs until `night_ends_hour`
the next morning, in the household's timezone.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from potluck.config import get_settings


def _tz() -> ZoneInfo:
    return ZoneInfo(get_settings().timezone)


def local(at: datetime | None = None) -> datetime:
    """A moment in the flat's own time zone, for anything a person reads."""
    return (at or now()).astimezone(_tz())


def now() -> datetime:
    """The one place the room asks for the time, so tests can pin it."""
    return datetime.now(UTC)


def room_date(at: datetime | None = None) -> date:
    """The evening `at` belongs to."""
    at = at or now()
    local = at.astimezone(_tz())
    return (local - timedelta(hours=get_settings().night_ends_hour)).date()


def night_end(for_date: date) -> datetime:
    """When the room for `for_date` closes, as an aware UTC datetime."""
    hour = get_settings().night_ends_hour
    local = datetime.combine(for_date + timedelta(days=1), time(hour=hour), tzinfo=_tz())
    return local.astimezone(UTC)
