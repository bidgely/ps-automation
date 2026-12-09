import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

FIELD_PATTERNS = {
    "member_name": re.compile(r"Member utility\s*Name\s*:\s*(.+)", re.IGNORECASE),
    "utility_id": re.compile(r"Member utility\s*Id\s*:\s*([0-9a-fA-F-]{36})", re.IGNORECASE),
    "state": re.compile(r"\bState\s*:\s*(.+)", re.IGNORECASE),
    "expected_users": re.compile(r"Number of Users\s*:\s*([\d,]+)", re.IGNORECASE),
    "meter_type": re.compile(r"Meter type\s*:\s*(\w+)", re.IGNORECASE),
    "timezone": re.compile(r"TimeZone\s*:\s*([\w/]+)", re.IGNORECASE),
    "historical_path": re.compile(r"Historical Files location\s*:\s*(\S+)", re.IGNORECASE),
    "awb_bundle": re.compile(r"AWB bundle\s*(\d+)", re.IGNORECASE),
    # Accepts "CX Live date: 2026-03-09" or "CX Live date : November 16, 2026"
    # or "Live 2026-03-09". Normalized to YYYY-MM-DD by _normalize_date below.
    "live_date": re.compile(
        r"(?:CX\s*Live\s*date|Live)\s*[:\-]?\s*"
        r"([A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})",
        re.IGNORECASE,
    ),
}

ALT_NAME_ACR_PATTERN = re.compile(r"Member utility\s+([^(]+?)\s*\(([^)]+)\)", re.IGNORECASE)

FLAG_KEYWORDS = {
    "demand": "demand",
    "awb": "awb",
    "solar": "solar",
}

_DATE_FORMATS = ("%Y-%m-%d", "%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y")


def _normalize_date(raw: Optional[str]) -> Optional[str]:
    """Parses a date in any of _DATE_FORMATS and returns it as YYYY-MM-DD,
    or None if it doesn't match any known format (left for the mandatory-field
    gate to then flag as invalid, rather than guessing)."""
    if not raw:
        return None
    raw = raw.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


@dataclass
class ParsedConfig:
    member_name: Optional[str] = None
    utility_id: Optional[str] = None
    state: Optional[str] = None
    expected_users: Optional[int] = None
    meter_type: Optional[str] = None
    timezone: Optional[str] = None       # raw ticket value, e.g. "Central"
    historical_path: Optional[str] = None
    acronym: Optional[str] = None
    catchup_path: Optional[str] = None
    live_date: Optional[str] = None       # normalized YYYY-MM-DD
    live_date_raw: Optional[str] = None   # exactly as written on the ticket
    awb_bundle: Optional[int] = None
    reporter: Optional[str] = None
    flags: list = field(default_factory=list)
    used_llm_fallback: bool = False


def _acronym_from_path(historical_path: str) -> Optional[str]:
    # s3://bidgely-nisc-prod-external/Historic/<acronym>/<timestamp>/
    m = re.search(r"Historic/([^/]+)/", historical_path)
    return m.group(1) if m else None


def _catchup_from_historical(historical_path: str) -> Optional[str]:
    m = re.match(r"(.*Historic/[^/]+/)\d+/?$", historical_path)
    return m.group(1) if m else None


def parse_description(description: str, summary: str = "", comments=None,
                       reporter: Optional[str] = None) -> ParsedConfig:
    cfg = ParsedConfig(reporter=reporter)
    comments = comments or []

    for field_name, pattern in FIELD_PATTERNS.items():
        match = pattern.search(description)
        if match:
            setattr(cfg, field_name, match.group(1).strip())

    # "Member utility X (acr)" form, when the "Name :" form didn't match
    if not cfg.member_name:
        alt = ALT_NAME_ACR_PATTERN.search(description)
        if alt:
            cfg.member_name = alt.group(1).strip()
            cfg.acronym = alt.group(2).strip()

    if cfg.expected_users:
        cfg.expected_users = int(str(cfg.expected_users).replace(",", ""))

    if cfg.awb_bundle:
        cfg.awb_bundle = int(cfg.awb_bundle)

    if not cfg.live_date:
        m = FIELD_PATTERNS["live_date"].search(summary)
        if m:
            cfg.live_date = m.group(1).strip()

    # live_date currently holds the raw matched text; normalize it, but keep
    # the raw text too so a HOLD or log can show exactly what NISC wrote.
    cfg.live_date_raw = cfg.live_date
    cfg.live_date = _normalize_date(cfg.live_date)

    if cfg.historical_path and not cfg.acronym:
        cfg.acronym = _acronym_from_path(cfg.historical_path)
    if cfg.historical_path:
        cfg.catchup_path = _catchup_from_historical(cfg.historical_path)

    text_for_flags = " ".join([description] + comments).lower()
    for keyword, flag in FLAG_KEYWORDS.items():
        if keyword in text_for_flags:
            cfg.flags.append(flag)

    return cfg


def is_valid_uuid(value: Optional[str]) -> bool:
    if not value:
        return False
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError):
        return False


def is_valid_date(value: Optional[str]) -> bool:
    # By the time this runs, cfg.live_date is already normalized to YYYY-MM-DD
    # (or None if it couldn't be parsed), so this just confirms that shape.
    if not value:
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False
