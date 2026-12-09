from typing import Optional

TZ_MAP = {
    "eastern": "America/New_York",
    "us/eastern": "America/New_York",
    "central": "America/Chicago",
    "us/central": "America/Chicago",
    "mountain": "America/Denver",
    "us/mountain": "America/Denver",
    "pacific": "America/Los_Angeles",
    "us/pacific": "America/Los_Angeles",
}

VALID_TICKET_TZ_VALUES = {"eastern", "central", "mountain", "pacific"}


def to_iana(ticket_tz_value: str) -> Optional[str]:
    return TZ_MAP.get(ticket_tz_value.strip().lower())


def is_valid_ticket_tz(ticket_tz_value: str) -> bool:
    return ticket_tz_value.strip().lower() in VALID_TICKET_TZ_VALUES
