from nisc_onboarding.parsing.ticket_parser import parse_description
from nisc_onboarding.core.intake import check_mandatory_fields, check_duplicates

GOOD_DESC = """
Member utility Name : Adams-Columbia Electric Co-op
Member utility Id : 114a349b-7fbf-42cd-b64d-7f00308fac31
State : Wisconsin
Number of Users : 36122
Meter type : AMI
TimeZone : Central
Historical Files location : Historic/acecwi/202609211321/
CX Live date: 2026-11-01
""".strip()


def test_all_fields_valid():
    cfg = parse_description(GOOD_DESC)
    result = check_mandatory_fields(cfg, historic_path_has_all_types=lambda p: True)
    assert result.passed
    assert result.missing_fields == []


def test_missing_utility_id():
    bad = GOOD_DESC.replace("Member utility Id : 114a349b-7fbf-42cd-b64d-7f00308fac31\n", "")
    cfg = parse_description(bad)
    result = check_mandatory_fields(cfg, historic_path_has_all_types=lambda p: True)
    assert not result.passed
    assert "utility_id" in result.missing_fields


def test_unknown_timezone_blocked():
    bad = GOOD_DESC.replace("TimeZone : Central", "TimeZone : Arizona")
    cfg = parse_description(bad)
    result = check_mandatory_fields(cfg, historic_path_has_all_types=lambda p: True)
    assert "timezone" in result.missing_fields


def test_duplicate_member_name_holds():
    cfg = parse_description(GOOD_DESC)
    result = check_duplicates(
        cfg, "NISCK-79",
        existing_clusters=[{"clusterName": "Adams-Columbia Electric Co-op", "clusterReference": "NISCK-14"}],
        existing_mappings={},
        open_runs=[],
    )
    assert not result.passed
    assert "already a cluster" in result.duplicate_reason


def test_own_cluster_after_restart_is_not_duplicate():
    cfg = parse_description(GOOD_DESC)
    result = check_duplicates(
        cfg, "NISCK-79",
        existing_clusters=[{"clusterName": "Adams-Columbia Electric Co-op", "clusterReference": "NISCK-79"}],
        existing_mappings={},
        open_runs=[],
    )
    assert result.passed and result.duplicate_is_own_resume


# --- New: loosened own-reference matching, against real confirmed data ---

def test_legacy_clusterreference_wellsboro_recognized_as_own():
    """Real example: NISCK-82's existing cluster has clusterReference
    'nisc_82Wellsboro', not the raw ticket key. Must still be recognized
    as this ticket's own cluster, not a foreign duplicate."""
    cfg = parse_description(GOOD_DESC.replace(
        "Member utility Name : Adams-Columbia Electric Co-op",
        "Member utility Name : Wellsboro Electric",
    ))
    result = check_duplicates(
        cfg, "NISCK-82",
        existing_clusters=[{"clusterName": "Wellsboro Electric", "clusterReference": "nisc_82Wellsboro"}],
        existing_mappings={},
        open_runs=[],
    )
    assert result.passed and result.duplicate_is_own_resume


def test_legacy_clusterreference_adams_columbia_recognized_as_own():
    """Real example: NISCK-79's existing cluster has clusterReference
    'NISCk_79' (different case, no hyphen)."""
    cfg = parse_description(GOOD_DESC)  # member_name = Adams-Columbia Electric Co-op
    result = check_duplicates(
        cfg, "NISCK-79",
        existing_clusters=[{"clusterName": "Adams-Columbia Electric Co-op", "clusterReference": "NISCk_79"}],
        existing_mappings={},
        open_runs=[],
    )
    assert result.passed and result.duplicate_is_own_resume


def test_legacy_clusterreference_bartlett_with_suffix_recognized_as_own():
    """Real example: NISCK-43's cluster has clusterReference
    'NISCk_43_Bartlettec' - number embedded with a descriptive suffix."""
    cfg = parse_description(GOOD_DESC.replace(
        "Member utility Name : Adams-Columbia Electric Co-op",
        "Member utility Name : Bartlett REC",
    ))
    result = check_duplicates(
        cfg, "NISCK-43",
        existing_clusters=[{"clusterName": "Bartlett REC", "clusterReference": "NISCk_43_Bartlettec"}],
        existing_mappings={},
        open_runs=[],
    )
    assert result.passed and result.duplicate_is_own_resume


def test_substring_number_does_not_false_positive():
    """Ticket NISCK-8 must NOT match a reference containing '82' (e.g.
    'nisc_82Wellsboro') just because '8' is a substring of '82' - the
    number must be bounded, not a loose substring."""
    cfg = parse_description(GOOD_DESC.replace(
        "Member utility Name : Adams-Columbia Electric Co-op",
        "Member utility Name : Wellsboro Electric",
    ))
    result = check_duplicates(
        cfg, "NISCK-8",  # NOT the real ticket for this member
        existing_clusters=[{"clusterName": "Wellsboro Electric", "clusterReference": "nisc_82Wellsboro"}],
        existing_mappings={},
        open_runs=[],
    )
    assert not result.passed
    assert "already a cluster" in result.duplicate_reason


def test_different_ticket_same_name_still_blocks():
    """A genuinely different ticket's number must still be treated as a
    foreign duplicate, not accidentally recognized as 'own'."""
    cfg = parse_description(GOOD_DESC)  # Adams-Columbia
    result = check_duplicates(
        cfg, "NISCK-14",  # wrong ticket - NISCk_79 belongs to NISCK-79
        existing_clusters=[{"clusterName": "Adams-Columbia Electric Co-op", "clusterReference": "NISCk_79"}],
        existing_mappings={},
        open_runs=[],
    )
    assert not result.passed
    assert "already a cluster" in result.duplicate_reason


def test_utility_id_mapping_also_uses_loosened_match():
    """The utility-ID-already-mapped branch must use the same loosened
    matching as the cluster-name branch, not a separate exact-match rule."""
    cfg = parse_description(GOOD_DESC)
    result = check_duplicates(
        cfg, "NISCK-79",
        existing_clusters=[],
        existing_mappings={cfg.utility_id: "NISCk_79"},
        open_runs=[],
    )
    assert result.passed and result.duplicate_is_own_resume
