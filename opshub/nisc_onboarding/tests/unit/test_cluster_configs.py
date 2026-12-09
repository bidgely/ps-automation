import json

from nisc_onboarding.core.cluster_configs import build_target_spec_for_member, diff_configs

# Trimmed but REAL response fragments from Wellsboro Electric's actual
# cluster configs (clusterId 7bc6c270-cc66-11f1-93f5-3b6a92d40fc6,
# confirmed live 2026-11-27) - only the groups/keys the target spec cares
# about, exactly as returned.
WELLSBORO_REAL_CONFIGS = {
    "event_subscriptions": json.dumps({
        "kvs": [
            {"key": "first_touch_point", "val": "USER_WELCOME", "configSource": "CLUSTER"},
        ]
    }),
    "email_moderation": json.dumps({
        "kvs": [
            {"key": "ms_email_to_be_sent_count", "val": "1", "configSource": "CLUSTER"},
        ]
    }),
    "launchpad_ingestion_configs": json.dumps({
        "kvs": [
            {"key": "parser_time_zone", "val": "America/New_York", "configSource": "CLUSTER"},
        ]
    }),
    "event_subscriptions.USER_WELCOME.ELECTRIC.DEFAULT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": "[]", "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.USER_WELCOME.ELECTRIC.OPT_IN": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": "[]", "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.USER_WELCOME.ELECTRIC.OPT_OUT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": "[]", "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.USER_WELCOME.OPT_IN": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.USER_WELCOME.OPT_OUT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.BILL_PROJECTION.ELECTRIC.DEFAULT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.BILL_PROJECTION.ELECTRIC.OPT_IN": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.BILL_PROJECTION.ELECTRIC.OPT_OUT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.BILL_PROJECTION.OPT_IN": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": "[]", "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.BILL_PROJECTION.OPT_OUT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": "[]", "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.NEIGHBOURHOOD_COMPARISON.ELECTRIC.DEFAULT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.NEIGHBOURHOOD_COMPARISON.ELECTRIC.OPT_IN": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.NEIGHBOURHOOD_COMPARISON.ELECTRIC.OPT_OUT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": '["Email"]', "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.NEIGHBOURHOOD_COMPARISON.OPT_IN": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": "[]", "configSource": "CLUSTER"}]}
    ),
    "event_subscriptions.NEIGHBOURHOOD_COMPARISON.OPT_OUT": json.dumps(
        {"kvs": [{"key": "delivery_modes", "val": "[]", "configSource": "CLUSTER"}]}
    ),
}


def test_target_spec_has_exactly_18_entries_for_eastern_member():
    spec = build_target_spec_for_member("Eastern")
    assert len(spec) == 18


def test_diff_against_wellsboros_own_real_data_shows_zero_changes_needed():
    """Wellsboro's real data, diffed against the spec derived FROM that
    same real data, must show every single entry already matching -
    proves the extraction and comparison logic is internally consistent,
    not just that it doesn't crash."""
    spec = build_target_spec_for_member("Eastern")  # Wellsboro's real ticket TZ
    results = diff_configs(WELLSBORO_REAL_CONFIGS, spec)

    assert len(results) == 18
    mismatches = [r for r in results if not r["matches"]]
    assert mismatches == [], f"Unexpected mismatches: {mismatches}"


def test_diff_detects_a_real_mismatch():
    """Sanity check the comparison actually detects differences, not just
    always reporting True."""
    spec = build_target_spec_for_member("Central")  # WRONG tz on purpose
    results = diff_configs(WELLSBORO_REAL_CONFIGS, spec)

    tz_result = next(r for r in results if r["key"] == "parser_time_zone")
    assert not tz_result["matches"]
    assert tz_result["current_value"] == "America/New_York"
    assert tz_result["target_value"] == "America/Chicago"


def test_diff_handles_a_missing_group_gracefully():
    """A brand-new cluster that's never been configured at all should
    report current_value=None, not raise."""
    spec = build_target_spec_for_member("Eastern")
    results = diff_configs({}, spec)  # no configs fetched at all

    assert len(results) == 18
    assert all(r["current_value"] is None for r in results)
    assert all(not r["matches"] for r in results)
