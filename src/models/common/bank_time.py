from datetime import datetime
from zoneinfo import ZoneInfo

BANK_TIMEZONE = ZoneInfo("Europe/Moscow")


def to_bank_time(value: datetime) -> datetime:
    """Interpret legacy naive timestamps as Moscow time; convert aware timestamps."""
    if not isinstance(value, datetime):
        raise TypeError("Time must be a datetime")
    if value.utcoffset() is None:
        return value.replace(tzinfo=BANK_TIMEZONE)
    return value.astimezone(BANK_TIMEZONE)


def bank_now() -> datetime:
    return datetime.now(BANK_TIMEZONE)
