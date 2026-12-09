"""Step 1: mandatory-field gate and duplicate checks.

Historical-path S3 existence and cluster-name/utility-id duplicate lookups
are read-only calls - safe in dry-run and live mode alike.
"""
import re
from dataclasses import dataclass, field
from typing import Optional

from ..parsing.ticket_parser import ParsedConfig, is_valid_date, is_valid_uuid
from ..parsing.timezones import is_valid_ticket_tz

VALID_METER_TYPES = {"AMI", "AMR", "NSM"}
REQUIRED_FILE_PREFIXES = ("BC_SCHEDULE_", "USERENROLL_D_", "RAW_D_", "BILLING_")


@dataclass
class IntakeResult:
    passed: bool
    missing_fields: list = field(default_factory=list)
    duplicate_reason: Optional[str] = None
    duplicate_is_own_resume: bool = False


def check_mandatory_fields(cfg: ParsedConfig, historic_path_has_all_types) -> IntakeResult:
    missing = []

    if not cfg.member_name:
        missing.append("member_name")
    if not is_valid_uuid(cfg.utility_id):
        missing.append("utility_id")
    if not cfg.state:
        missing.append("state")
    if not cfg.expected_users or cfg.expected_users <= 0:
        missing.append("expected_users")
    if cfg.meter_type not in VALID_METER_TYPES:
        missing.append("meter_type")
    if not cfg.timezone or not is_valid_ticket_tz(cfg.timezone):
        missing.append("timezone")
    if not cfg.historical_path or not historic_path_has_all_types(cfg.historical_path):
        missing.append("historical_path")
    if not is_valid_date(cfg.live_date):
        missing.append("live_date")

    return IntakeResult(passed=not missing, missing_fields=missing)


def _ticket_number(ticket_key: str) -> Optional[str]:
    """Extracts the numeric part of a Jira key, e.g. 'NISCK-82' -> '82'."""
    m = re.search(r"-(\d+)$", ticket_key or "")
    return m.group(1) if m else None


def _reference_belongs_to_ticket(reference: str, ticket_key: str) -> bool:
    """Is this clusterReference this ticket's own cluster?

    New clusters created by this tool use the raw ticket key as
    clusterReference (e.g. "NISCK-14") per Hemant's confirmation, so an
    exact match covers every future case. But existing clusters predate
    that convention and use human-typed references that just embed the
    ticket number somewhere - confirmed real examples: "nisc_82Wellsboro"
    (NISCK-82), "NISCk_79" (NISCK-79), "NISCk_43_Bartlettec" (NISCK-43),
    "NISCK_59_COMO" (NISCK-59). A bare substring check risks false
    positives (ticket "8" matching inside "82"), so this requires the
    number to be bounded by non-digits on both sides.
    """
    reference = reference or ""
    if reference == ticket_key:
        return True
    ticket_num = _ticket_number(ticket_key)
    if not ticket_num:
        return False
    pattern = rf"(?<!\d){re.escape(ticket_num)}(?!\d)"
    return bool(re.search(pattern, reference))


def check_duplicates(cfg: ParsedConfig, ticket_key: str, *, existing_clusters: list,
                      existing_mappings: dict, open_runs: list) -> IntakeResult:
    """existing_clusters: [{"clusterName": ..., "clusterReference": ...}, ...] from
    data-server GET pilot/10068 (read-only).
    existing_mappings: {utility_id: clusterReference} from UtilityClusters GET (read-only).
    open_runs: [{"ticket": ..., "member_name":..., "utility_id":..., "acronym":...,
                 "historical_path":...}] from the run store."""
    name_norm = (cfg.member_name or "").strip().lower().replace(" ", "")

    for cluster in existing_clusters:
        existing_name_norm = cluster.get("clusterName", "").strip().lower().replace(" ", "")
        if existing_name_norm == name_norm:
            if _reference_belongs_to_ticket(cluster.get("clusterReference", ""), ticket_key):
                return IntakeResult(passed=True, duplicate_is_own_resume=True)
            return IntakeResult(passed=False, duplicate_reason="member name already a cluster")

    if cfg.utility_id in existing_mappings:
        mapped_cluster_ref = existing_mappings[cfg.utility_id] or ""
        if _reference_belongs_to_ticket(mapped_cluster_ref, ticket_key):
            return IntakeResult(passed=True, duplicate_is_own_resume=True)
        return IntakeResult(passed=False, duplicate_reason="utility ID already mapped")

    for run in open_runs:
        if run["ticket"] == ticket_key:
            continue
        if run.get("utility_id") == cfg.utility_id or run.get("acronym") == cfg.acronym:
            return IntakeResult(passed=False, duplicate_reason=f"open run {run['ticket']} shares utility ID or acronym")
        if run.get("historical_path") == cfg.historical_path:
            return IntakeResult(passed=False, duplicate_reason=f"historical path already ingested by {run['ticket']}")

    return IntakeResult(passed=True)


def missing_fields_comment(missing_fields: list) -> str:
    pretty = ", ".join(missing_fields)
    return (
        f"This ticket is missing or has invalid required fields: {pretty}. "
        f"Could you please update the ticket with the correct values? Thanks."
    )
