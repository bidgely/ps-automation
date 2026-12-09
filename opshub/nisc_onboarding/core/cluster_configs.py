"""Step 4 target spec and diff tool - READ-ONLY. No write logic here yet.

TARGET_SPEC below is reconstructed from a real GET against Wellsboro
Electric's live cluster (clusterId 7bc6c270-cc66-11f1-93f5-3b6a92d40fc6,
confirmed 2026-11-27), filtered to exactly the 18 keys whose configSource
is "CLUSTER" (i.e. overridden at this specific cluster, not inherited from
PILOT/GLOBAL) - these are, by construction, the keys the onboarding
process itself is responsible for setting. All 18 share the same
lastUpdatedTimestamp (1792495372/1792495373), strongly suggesting they
were written together in one batched operation - NOT 18 separate calls,
despite the PRD's "18 config POSTs" wording.

IMPORTANT, confirmed from real data, correcting the PRD's description:
delivery_modes is NOT uniformly set to [] across all three events. The
per-event pattern differs:
  USER_WELCOME:              .ELECTRIC.DEFAULT/.OPT_IN/.OPT_OUT -> []
                              bare .OPT_IN/.OPT_OUT             -> ["Email"]
  BILL_PROJECTION:            .ELECTRIC.DEFAULT/.OPT_IN/.OPT_OUT -> ["Email"]
                              bare .OPT_IN/.OPT_OUT             -> []
  NEIGHBOURHOOD_COMPARISON:   .ELECTRIC.DEFAULT/.OPT_IN/.OPT_OUT -> ["Email"]
                              bare .OPT_IN/.OPT_OUT             -> []
This is the opposite of a simple "set everything to []" rule - a generic
write function must apply the PER-EVENT target, not a blanket value.

The actual write endpoint/payload shape for posting these is STILL
UNCONFIRMED - unlike get_pilot_clusters and map_cluster, there is no real
script example for this yet. Do not guess it; building the diff tool
below is useful on its own and doesn't require it.

ASSUMPTION WORTH CONFIRMING WITH HEMANT: this spec assumes every new NISC
member should get an IDENTICAL set of 18 target values (same as
Wellsboro's). That may be right - these look like fixed SOP constants,
not member-specific settings - but it hasn't been explicitly confirmed,
and parser_time_zone obviously isn't actually universal (it should match
each member's own timezone, not always America/New_York - see
build_target_spec_for_member below, which parameterizes that one field).
"""
from typing import Optional

from ..parsing.timezones import to_iana

# (group, key) -> target value, exactly as confirmed from Wellsboro's real
# CLUSTER-level overrides. parser_time_zone is handled separately since it's
# member-specific (see build_target_spec_for_member).
_FIXED_TARGET_SPEC = {
    ("event_subscriptions", "first_touch_point"): "USER_WELCOME",
    ("email_moderation", "ms_email_to_be_sent_count"): "1",

    ("event_subscriptions.USER_WELCOME.ELECTRIC.DEFAULT", "delivery_modes"): "[]",
    ("event_subscriptions.USER_WELCOME.ELECTRIC.OPT_IN", "delivery_modes"): "[]",
    ("event_subscriptions.USER_WELCOME.ELECTRIC.OPT_OUT", "delivery_modes"): "[]",
    ("event_subscriptions.USER_WELCOME.OPT_IN", "delivery_modes"): '["Email"]',
    ("event_subscriptions.USER_WELCOME.OPT_OUT", "delivery_modes"): '["Email"]',

    ("event_subscriptions.BILL_PROJECTION.ELECTRIC.DEFAULT", "delivery_modes"): '["Email"]',
    ("event_subscriptions.BILL_PROJECTION.ELECTRIC.OPT_IN", "delivery_modes"): '["Email"]',
    ("event_subscriptions.BILL_PROJECTION.ELECTRIC.OPT_OUT", "delivery_modes"): '["Email"]',
    ("event_subscriptions.BILL_PROJECTION.OPT_IN", "delivery_modes"): "[]",
    ("event_subscriptions.BILL_PROJECTION.OPT_OUT", "delivery_modes"): "[]",

    ("event_subscriptions.NEIGHBOURHOOD_COMPARISON.ELECTRIC.DEFAULT", "delivery_modes"): '["Email"]',
    ("event_subscriptions.NEIGHBOURHOOD_COMPARISON.ELECTRIC.OPT_IN", "delivery_modes"): '["Email"]',
    ("event_subscriptions.NEIGHBOURHOOD_COMPARISON.ELECTRIC.OPT_OUT", "delivery_modes"): '["Email"]',
    ("event_subscriptions.NEIGHBOURHOOD_COMPARISON.OPT_IN", "delivery_modes"): "[]",
    ("event_subscriptions.NEIGHBOURHOOD_COMPARISON.OPT_OUT", "delivery_modes"): "[]",
}

PARSER_TIME_ZONE_GROUP = "launchpad_ingestion_configs"
PARSER_TIME_ZONE_KEY = "parser_time_zone"


def build_target_spec_for_member(ticket_timezone: Optional[str]) -> dict:
    """ticket_timezone is the ticket's raw value (e.g. "Eastern"), converted
    to IANA via parsing.timezones.to_iana. Falls back to leaving
    parser_time_zone out of the spec entirely if the ticket's timezone
    can't be mapped, rather than guessing a default."""
    spec = dict(_FIXED_TARGET_SPEC)
    iana_tz = to_iana(ticket_timezone) if ticket_timezone else None
    if iana_tz:
        spec[(PARSER_TIME_ZONE_GROUP, PARSER_TIME_ZONE_KEY)] = iana_tz
    return spec


def _extract_current_value(configs: dict, group: str, key: str):
    """configs is the raw {"group_name": "<json string>", ...} shape
    returned by DataServerClient.get_cluster_configs(). Returns the kv
    entry's val string, or None if the group/key doesn't exist at all."""
    import json
    raw = configs.get(group)
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    for kv in parsed.get("kvs", []):
        if kv.get("key") == key:
            return kv.get("val")
    return None


def diff_configs(current_configs: dict, target_spec: dict) -> list:
    """Read-only comparison - makes no network calls, writes nothing.
    Returns a list of {"group", "key", "current_value", "target_value",
    "matches"} for every (group, key) in target_spec, so you can see
    exactly what Step 4 would need to change before anything writes it."""
    results = []
    for (group, key), target_value in target_spec.items():
        current_value = _extract_current_value(current_configs, group, key)
        results.append({
            "group": group,
            "key": key,
            "current_value": current_value,
            "target_value": target_value,
            "matches": current_value == target_value,
        })
    return results
