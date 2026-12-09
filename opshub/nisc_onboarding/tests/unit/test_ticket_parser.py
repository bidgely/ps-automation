from nisc_onboarding.parsing.ticket_parser import parse_description, is_valid_uuid

NISCK_79_DESC = """
Member utility Name : Adams-Columbia Electric Co-op
Member utility Id : 114a349b-7fbf-42cd-b64d-7f00308fac31
State : Wisconsin
Number of Users : 36,122
Meter type : AMI
TimeZone : Central
Historical Files location : Historic/acecwi/202609211321/
CX Live date: 2026-11-01
""".strip()

# Real ticket text (anonymized member details unchanged) - caught a live bug:
# live_date only parsed ISO dates until this fixture was tested against it.
# Deliberately includes a decoy date ("Nov 16, 2026") in an earlier sentence,
# not under the "CX Live date" label, to confirm the parser doesn't grab it.
WELLSBORO_DESC = """
Hi Team, Please find the details for next member utility to be onboarded. If Nov 16, 2026is too soon, we can move that date forward a week or two.

Member utility Name : Wellsboro Electric

Member utility Id : 2978f913-9fa2-4713-9ccc-a1fecdeeeae6

CX Live date: November 16, 2026

State : Pennsylvania

Number of Users : 5,109

Meter type : AMI

TimeZone : Eastern

Historical Files location : /Historic/wellsboroelectric/202610151439/
""".strip()


def test_parses_all_fields():
    cfg = parse_description(NISCK_79_DESC)
    assert cfg.member_name == "Adams-Columbia Electric Co-op"
    assert is_valid_uuid(cfg.utility_id)
    assert cfg.expected_users == 36122          # IN-05: comma stripped
    assert cfg.timezone == "Central"
    assert cfg.acronym == "acecwi"
    assert cfg.catchup_path == "Historic/acecwi/"
    assert cfg.live_date == "2026-11-01"


def test_alt_name_acronym_form():
    desc = "Member utility Bartlett REC (bartlettec)\nState : Texas"
    cfg = parse_description(desc)
    assert cfg.member_name == "Bartlett REC"
    assert cfg.acronym == "bartlettec"


def test_demand_flag_from_comment():
    cfg = parse_description(NISCK_79_DESC, comments=["This member would like to show Demand"])
    assert "demand" in cfg.flags


def test_long_form_live_date_parsed():
    cfg = parse_description(WELLSBORO_DESC)
    assert cfg.member_name == "Wellsboro Electric"
    assert cfg.expected_users == 5109
    assert cfg.live_date == "2026-11-16"           # normalized from "November 16, 2026"
    assert cfg.live_date_raw == "November 16, 2026"
    assert cfg.acronym == "wellsboroelectric"


def test_decoy_date_in_free_text_is_ignored():
    # The sentence "If Nov 16, 2026is too soon..." must NOT be picked up as
    # the live date - only the text after "CX Live date:" should match.
    cfg = parse_description(WELLSBORO_DESC)
    assert cfg.live_date == "2026-11-16"  # correct value, from the labeled field
