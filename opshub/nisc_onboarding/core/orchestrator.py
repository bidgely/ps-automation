"""Run state machine for steps 1-4 (the only steps with real, wired logic -
see static/nisc_app.html's STEP_CATALOG for 5-16, which stay "not built").

Deliberately NOT a generic 16-step engine: 5-16 have no real step logic to
drive yet (they need S3/Trino/SQS access this tool doesn't have confirmed -
see the Phase crosswalk). Building a generic plugin engine for steps that
don't exist yet would be scaffolding theater. This drives exactly the four
steps that are real today, and is structured so adding step 5+ later means
adding one more entry to STEP_PLUGINS, not rearchitecting.

Design, driven by what's actually confirmed about the two write-steps:
  - Step 1 (intake): read-only re-check of state the parse endpoints already
    computed. No gate - nothing to approve, nothing to break.
  - Step 2 (create-cluster) and Step 3 (map-cluster): REAL writes against
    NA2. Every write method in data_server.py defaults to dry_run=True for a
    reason - and Step 3 in particular has NO confirmed-safe re-run behavior
    (Hemant: "not sure"). So these two are gated: the orchestrator always
    runs them dry-run first, parks the run in "held_for_approval" with the
    dry-run result attached, and only calls the real endpoint once a human
    calls approve() with their name. It never auto-escalates dry_run to real.
  - Step 4 (config diff): read-only (no write endpoint exists yet - see
    cluster_configs.py's module docstring), so it runs automatically like
    step 1.

Kill switch: a single S3-backed flag (store.get_kill_switch/set_kill_switch)
checked at the top of advance_run(). When active, advance_run does not call
anything - it returns the run untouched with blocked_reason set. This is the
one global stop-everything control; it does not require editing any
individual run.
"""
import datetime
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import cluster_configs as cc
from . import intake as intake_core
from .. import store
from ..integrations.data_server import DataServerClient, DataServerError

STEP_IDS = ["step_1_intake", "step_2_create_cluster", "step_3_map_cluster", "step_4_config_diff"]

MAX_ATTEMPTS = 3

# Statuses a step can be in. "held_for_approval" is only reached by gated
# steps; non-gated steps go straight not_started -> succeeded/failed/blocked.
TERMINAL_OK = ("succeeded", "skipped")


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


@dataclass
class StepOutcome:
    status: str  # succeeded | failed | blocked | held_for_approval
    detail: object = None
    message: str = ""


@dataclass
class StepPlugin:
    step_id: str
    name: str
    gated: bool  # True = real side effect, needs dry-run-first + human approval
    run_check: Callable  # (ticket) -> StepOutcome   -- auto path (ungated) or dry-run (gated)
    run_real: Optional[Callable] = None  # (ticket, approved_by) -> StepOutcome -- gated only


# ---- Step 1: intake -------------------------------------------------------
def _step1_check(ticket):
    if not ticket:
        return StepOutcome("blocked", message="Ticket has not been parsed yet - run Parse first.")
    if ticket.get("intake_passed") is not True:
        return StepOutcome(
            "failed",
            detail={"missing_fields": ticket.get("missing_fields")},
            message="Mandatory-field intake check did not pass.",
        )
    if ticket.get("duplicate_passed") is False:
        return StepOutcome(
            "failed",
            detail={"duplicate_reason": ticket.get("duplicate_reason")},
            message="Duplicate check failed - looks like this utility/cluster already exists.",
        )
    return StepOutcome("succeeded", detail={
        "intake_passed": True,
        "duplicate_passed": ticket.get("duplicate_passed"),
    })


# ---- Step 2: create cluster -----------------------------------------------
def _step2_dry(ticket):
    cfg = ticket.get("config", {})
    try:
        client = DataServerClient()
        result = client.create_cluster(cfg.get("member_name"), ticket["key"], dry_run=True)
    except DataServerError as e:
        return StepOutcome("blocked", message=str(e))
    if result.get("status") == "exists":
        # Idempotent - a cluster already exists for this name. Nothing to
        # approve; record it and move on like a succeeded step.
        return StepOutcome("succeeded", detail=result, message="Cluster already exists - reused.")
    return StepOutcome("held_for_approval", detail=result,
                        message="Dry-run OK. Approve to create this cluster for real in NA2.")


def _step2_real(ticket, approved_by):
    cfg = ticket.get("config", {})
    try:
        client = DataServerClient()
        result = client.create_cluster(cfg.get("member_name"), ticket["key"], dry_run=False)
    except DataServerError as e:
        return StepOutcome("failed", message=str(e))
    if result.get("status") in ("created", "exists"):
        cluster = result.get("cluster", {})
        ticket["cluster_id"] = cluster.get("clusterId")
        store.save_ticket(ticket["key"], ticket)
        return StepOutcome("succeeded", detail=result)
    return StepOutcome("failed", detail=result, message="Unexpected response from create_cluster.")


# ---- Step 3: map cluster ---------------------------------------------------
def _step3_dry(ticket):
    if not ticket.get("cluster_id"):
        return StepOutcome("blocked", message="No cluster_id yet - step 2 must succeed first.")
    cfg = ticket.get("config", {})
    try:
        client = DataServerClient()
        result = client.map_cluster(cfg.get("utility_id"), ticket["cluster_id"], dry_run=True)
    except DataServerError as e:
        return StepOutcome("blocked", message=str(e))
    if result.get("status") == "exists":
        return StepOutcome("succeeded", detail=result, message="Mapping already exists - reused.")
    if result.get("status") == "conflict":
        return StepOutcome("failed", detail=result,
                            message="This utility is already mapped to a DIFFERENT cluster.")
    msg = "Dry-run OK. Approve to map this cluster for real in NA2."
    if result.get("precheck_skipped"):
        msg += (" NOTE: the existing-mapping precheck is unconfirmed and was skipped (see "
                "data_server.py) - re-run safety for this endpoint is NOT confirmed. "
                "Check manually before approving if this ticket may have been mapped before.")
    return StepOutcome("held_for_approval", detail=result, message=msg)


def _step3_real(ticket, approved_by):
    cfg = ticket.get("config", {})
    try:
        client = DataServerClient()
        result = client.map_cluster(cfg.get("utility_id"), ticket["cluster_id"], dry_run=False)
    except DataServerError as e:
        return StepOutcome("failed", message=str(e))
    if result.get("status") == "mapped":
        return StepOutcome("succeeded", detail=result)
    return StepOutcome("failed", detail=result, message="Unexpected response from map_cluster.")


# ---- Step 4: config diff (read-only) --------------------------------------
def _step4_check(ticket):
    if not ticket.get("cluster_id"):
        return StepOutcome("blocked", message="No cluster_id yet - step 2 must succeed first.")
    cfg = ticket.get("config", {})
    tz = cfg.get("timezone")
    if not tz:
        return StepOutcome("blocked", message="Ticket has no parsed timezone - re-run parse.")
    try:
        client = DataServerClient()
        current = client.get_cluster_configs(ticket["cluster_id"])
    except DataServerError as e:
        return StepOutcome("blocked", message=str(e))
    target = cc.build_target_spec_for_member(tz)
    results = cc.diff_configs(current, target)
    mismatches = [r for r in results if not r["matches"]]
    return StepOutcome(
        "succeeded",
        detail={"total_checked": len(results), "mismatch_count": len(mismatches), "results": results},
        message=(
            f"{len(mismatches)} of {len(results)} config keys differ from target. "
            "No write endpoint exists yet, so nothing was changed - this is a report only."
        ),
    )


STEP_PLUGINS = {
    "step_1_intake": StepPlugin("step_1_intake", "Intake & duplicate check", gated=False, run_check=_step1_check),
    "step_2_create_cluster": StepPlugin(
        "step_2_create_cluster", "Create cluster", gated=True, run_check=_step2_dry, run_real=_step2_real,
    ),
    "step_3_map_cluster": StepPlugin(
        "step_3_map_cluster", "Map cluster to utility", gated=True, run_check=_step3_dry, run_real=_step3_real,
    ),
    "step_4_config_diff": StepPlugin(
        "step_4_config_diff", "Cluster config diff (read-only)", gated=False, run_check=_step4_check,
    ),
}


def _blank_step():
    return {"status": "not_started", "attempts": 0, "detail": None, "message": "",
            "started_at": None, "finished_at": None, "approved_by": None}


def new_run(ticket_key):
    return {
        "ticket_key": ticket_key,
        "status": "not_started",  # not_started | running | held | blocked | completed | failed_max_retries
        "blocked_reason": None,
        "steps": {sid: _blank_step() for sid in STEP_IDS},
        "created_at": _now(),
        "updated_at": _now(),
    }


def get_or_create_run(ticket_key):
    run = store.get_run(ticket_key)
    if run is None:
        run = new_run(ticket_key)
        store.save_run(ticket_key, run)
    # Backfill in case STEP_IDS grows later and an old run doesn't have a key yet.
    changed = False
    for sid in STEP_IDS:
        if sid not in run["steps"]:
            run["steps"][sid] = _blank_step()
            changed = True
    if changed:
        store.save_run(ticket_key, run)
    return run


def _recompute_status(run):
    statuses = [run["steps"][sid]["status"] for sid in STEP_IDS]
    if all(s in TERMINAL_OK for s in statuses):
        run["status"] = "completed"
    elif any(s == "held_for_approval" for s in statuses):
        run["status"] = "held"
    elif any(s == "blocked" for s in statuses):
        run["status"] = "blocked"
    elif any(s == "failed_max_retries" for s in statuses):
        run["status"] = "failed_max_retries"
    elif any(s == "failed" for s in statuses):
        run["status"] = "running"  # failed-but-retryable keeps the run "running"
    elif any(s == "not_started" for s in statuses):
        run["status"] = "running" if any(s in TERMINAL_OK for s in statuses) else "not_started"
    else:
        run["status"] = "running"


def _next_actionable_step(run):
    """First step that isn't in a terminal-OK state, in STEP_IDS order.
    A step ahead of an unfinished one is never touched (strict ordering)."""
    for sid in STEP_IDS:
        if run["steps"][sid]["status"] not in TERMINAL_OK:
            return sid
    return None


def advance_run(ticket_key, approved_by=None):
    """Advances a ticket's run by exactly one step-action. Safe to call
    repeatedly (e.g. a poll button) - it's a no-op once blocked/held/done."""
    kill = store.get_kill_switch()
    if kill.get("active"):
        run = get_or_create_run(ticket_key)
        run["blocked_reason"] = f"Kill switch is active (set by {kill.get('set_by', 'unknown')}). No step was run."
        store.save_run(ticket_key, run)
        return run

    ticket = store.get_ticket(ticket_key)
    run = get_or_create_run(ticket_key)
    run["blocked_reason"] = None

    step_id = _next_actionable_step(run)
    if step_id is None:
        run["status"] = "completed"
        run["updated_at"] = _now()
        store.save_run(ticket_key, run)
        return run

    plugin = STEP_PLUGINS[step_id]
    step = run["steps"][step_id]

    if step["status"] == "failed_max_retries":
        run["blocked_reason"] = f"{step_id} hit {MAX_ATTEMPTS} failed attempts - needs manual investigation."
        _recompute_status(run)
        store.save_run(ticket_key, run)
        return run

    if step["status"] == "held_for_approval":
        if not plugin.gated:
            # Shouldn't happen, but don't crash a run over a bad state.
            outcome = plugin.run_check(ticket)
        elif not approved_by:
            run["blocked_reason"] = f"{step_id} is waiting for approval."
            _recompute_status(run)
            store.save_run(ticket_key, run)
            return run
        else:
            step["started_at"] = step["started_at"] or _now()
            outcome = plugin.run_real(ticket, approved_by)
            if outcome.status == "succeeded":
                step["approved_by"] = approved_by
    else:
        step["started_at"] = step["started_at"] or _now()
        outcome = plugin.run_check(ticket)

    step["attempts"] += 1
    step["status"] = outcome.status
    step["detail"] = outcome.detail
    step["message"] = outcome.message
    if outcome.status in TERMINAL_OK:
        step["finished_at"] = _now()
    elif outcome.status == "failed" and step["attempts"] >= MAX_ATTEMPTS:
        step["status"] = "failed_max_retries"
        step["finished_at"] = _now()

    run["updated_at"] = _now()
    _recompute_status(run)
    store.save_run(ticket_key, run)
    return run


def reset_step(ticket_key, step_id):
    """Manual escape hatch for a step stuck at failed_max_retries (or any
    step an engineer wants to re-run) - clears attempts/status, keeps the
    run's history intact otherwise."""
    run = get_or_create_run(ticket_key)
    if step_id not in run["steps"]:
        raise KeyError(step_id)
    run["steps"][step_id] = _blank_step()
    run["blocked_reason"] = None
    run["updated_at"] = _now()
    _recompute_status(run)
    store.save_run(ticket_key, run)
    return run
