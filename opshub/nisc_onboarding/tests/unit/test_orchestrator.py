"""Tests for core/orchestrator.py's run state machine, against an in-memory
fake store (no S3, no real NA2/Jira calls) so these run anywhere."""
import pytest

from nisc_onboarding import store
from nisc_onboarding.core import orchestrator
from nisc_onboarding.integrations.data_server import DataServerClient


@pytest.fixture
def fake_store(monkeypatch):
    tickets = {}
    runs = {}
    kill = {"active": False, "set_by": None, "set_at": None, "reason": None}

    def get_ticket(key):
        return tickets.get(key)

    def save_ticket(key, data):
        record = dict(data)
        record["key"] = key
        tickets[key] = record
        return record

    def get_run(key):
        return runs.get(key)

    def save_run(key, data):
        record = dict(data)
        record["ticket_key"] = key
        runs[key] = record
        return record

    def load_runs():
        return list(runs.values())

    def get_kill_switch():
        return dict(kill)

    def set_kill_switch(active, set_by, reason=None):
        kill.update({"active": active, "set_by": set_by, "reason": reason})
        return dict(kill)

    monkeypatch.setattr(store, "get_ticket", get_ticket)
    monkeypatch.setattr(store, "save_ticket", save_ticket)
    monkeypatch.setattr(store, "get_run", get_run)
    monkeypatch.setattr(store, "save_run", save_run)
    monkeypatch.setattr(store, "load_runs", load_runs)
    monkeypatch.setattr(store, "get_kill_switch", get_kill_switch)
    monkeypatch.setattr(store, "set_kill_switch", set_kill_switch)
    monkeypatch.setattr(store, "get_post_token", lambda: "fake-token")

    return {"tickets": tickets, "runs": runs}


def _parsed_ticket(key="NISCK-100", **overrides):
    cfg = {
        "member_name": "Test Electric",
        "utility_id": "util-123",
        "timezone": "America/New_York",
    }
    cfg.update(overrides.pop("config", {}))
    ticket = {
        "key": key,
        "config": cfg,
        "intake_passed": True,
        "missing_fields": [],
        "duplicate_passed": True,
        "duplicate_reason": None,
    }
    ticket.update(overrides)
    return ticket


def test_get_or_create_run_is_idempotent(fake_store):
    run1 = orchestrator.get_or_create_run("NISCK-1")
    run2 = orchestrator.get_or_create_run("NISCK-1")
    assert run1["ticket_key"] == run2["ticket_key"] == "NISCK-1"
    assert set(run1["steps"].keys()) == set(orchestrator.STEP_IDS)
    assert all(s["status"] == "not_started" for s in run1["steps"].values())


def test_advance_blocks_before_ticket_is_parsed(fake_store):
    run = orchestrator.advance_run("NISCK-2")
    step1 = run["steps"]["step_1_intake"]
    assert step1["status"] == "blocked"
    assert "Parse" in step1["message"]
    assert run["status"] == "blocked"


def test_step1_succeeds_for_a_parsed_ticket(fake_store):
    store.save_ticket("NISCK-3", _parsed_ticket("NISCK-3"))
    run = orchestrator.advance_run("NISCK-3")
    assert run["steps"]["step_1_intake"]["status"] == "succeeded"
    assert run["steps"]["step_2_create_cluster"]["status"] == "not_started"
    assert run["status"] == "running"


def test_step1_fails_on_duplicate(fake_store):
    store.save_ticket("NISCK-4", _parsed_ticket(
        "NISCK-4", duplicate_passed=False, duplicate_reason="already onboarded",
    ))
    run = orchestrator.advance_run("NISCK-4")
    step1 = run["steps"]["step_1_intake"]
    assert step1["status"] == "failed"
    assert step1["attempts"] == 1


def test_step2_holds_for_approval_then_approves(fake_store, monkeypatch):
    store.save_ticket("NISCK-5", _parsed_ticket("NISCK-5"))

    monkeypatch.setattr(DataServerClient, "find_cluster_by_name", lambda self, name, pilot_id=None: None)
    monkeypatch.setattr(DataServerClient, "get_pilot_clusters", lambda self, pilot_id=None: [])

    # advance #1: step 1 (intake)
    run = orchestrator.advance_run("NISCK-5")
    assert run["steps"]["step_1_intake"]["status"] == "succeeded"

    # advance #2: step 2 dry-run -> held for approval, no real POST made
    run = orchestrator.advance_run("NISCK-5")
    step2 = run["steps"]["step_2_create_cluster"]
    assert step2["status"] == "held_for_approval"
    assert step2["detail"]["status"] == "dry_run"
    assert run["status"] == "held"

    # advance #3 with no approver: still held, nothing executed
    run = orchestrator.advance_run("NISCK-5")
    assert run["steps"]["step_2_create_cluster"]["status"] == "held_for_approval"
    assert run["blocked_reason"] == "step_2_create_cluster is waiting for approval."

    # advance #4 with an approver: real call fires
    monkeypatch.setattr(
        DataServerClient, "create_cluster",
        lambda self, name, ref, dry_run=True: {"status": "created", "cluster": {"clusterId": "c-1"}},
    )
    run = orchestrator.advance_run("NISCK-5", approved_by="hemant")
    step2 = run["steps"]["step_2_create_cluster"]
    assert step2["status"] == "succeeded"
    assert step2["approved_by"] == "hemant"
    ticket = store.get_ticket("NISCK-5")
    assert ticket["cluster_id"] == "c-1"


def test_step3_surfaces_precheck_skipped_warning(fake_store, monkeypatch):
    store.save_ticket("NISCK-6", _parsed_ticket("NISCK-6", cluster_id="c-9",
                                                 intake_passed=True, duplicate_passed=True))
    # Force the run straight to step 3 by pre-marking steps 1 as done.
    run = orchestrator.get_or_create_run("NISCK-6")
    run["steps"]["step_1_intake"]["status"] = "succeeded"
    run["steps"]["step_2_create_cluster"]["status"] = "succeeded"
    store.save_run("NISCK-6", run)

    from nisc_onboarding.integrations.data_server import DataServerError

    def fake_get_mappings(self, pilot_id=None):
        raise DataServerError("404 - no confirmed GET for this endpoint", 404)

    monkeypatch.setattr(DataServerClient, "get_utility_cluster_mappings", fake_get_mappings)

    run = orchestrator.advance_run("NISCK-6")
    step3 = run["steps"]["step_3_map_cluster"]
    assert step3["status"] == "held_for_approval"
    assert "precheck" in step3["message"].lower()
    assert step3["detail"]["precheck_skipped"]


def test_step4_runs_automatically_with_no_approval_needed(fake_store, monkeypatch):
    store.save_ticket("NISCK-7", _parsed_ticket("NISCK-7", cluster_id="c-9"))
    run = orchestrator.get_or_create_run("NISCK-7")
    for sid in ("step_1_intake", "step_2_create_cluster", "step_3_map_cluster"):
        run["steps"][sid]["status"] = "succeeded"
    store.save_run("NISCK-7", run)

    monkeypatch.setattr(DataServerClient, "get_cluster_configs", lambda self, cid: {})

    run = orchestrator.advance_run("NISCK-7")
    step4 = run["steps"]["step_4_config_diff"]
    assert step4["status"] == "succeeded"
    assert "mismatch_count" in step4["detail"]
    assert run["status"] == "completed"


def test_kill_switch_blocks_every_ticket(fake_store):
    store.save_ticket("NISCK-8", _parsed_ticket("NISCK-8"))
    store.set_kill_switch(True, "hemant", "pausing for the night")

    run = orchestrator.advance_run("NISCK-8")
    assert run["steps"]["step_1_intake"]["status"] == "not_started"
    assert "Kill switch is active" in run["blocked_reason"]

    store.set_kill_switch(False, "hemant")
    run = orchestrator.advance_run("NISCK-8")
    assert run["steps"]["step_1_intake"]["status"] == "succeeded"


def test_failed_step_hits_max_retries_and_blocks(fake_store, monkeypatch):
    store.save_ticket("NISCK-9", _parsed_ticket("NISCK-9"))
    run = orchestrator.get_or_create_run("NISCK-9")
    run["steps"]["step_1_intake"]["status"] = "succeeded"
    store.save_run("NISCK-9", run)

    monkeypatch.setattr(
        DataServerClient, "find_cluster_by_name",
        lambda self, name, pilot_id=None: (_ for _ in ()).throw(
            __import__("nisc_onboarding.integrations.data_server", fromlist=["DataServerError"]).DataServerError(
                "NA2 token rejected", 401,
            )
        ),
    )

    run = None
    for _ in range(orchestrator.MAX_ATTEMPTS):
        run = orchestrator.advance_run("NISCK-9")
    step2 = run["steps"]["step_2_create_cluster"]
    assert step2["attempts"] == orchestrator.MAX_ATTEMPTS
    # a DataServerError inside create_cluster's dry path returns "blocked",
    # not "failed" - blocked doesn't retry-count toward failed_max_retries,
    # it just reports the error and waits. Confirm the run reflects that
    # honestly rather than silently spinning.
    assert step2["status"] == "blocked"
    assert run["status"] == "blocked"


def test_reset_step_clears_a_stuck_step(fake_store):
    store.save_ticket("NISCK-10", _parsed_ticket("NISCK-10"))
    run = orchestrator.get_or_create_run("NISCK-10")
    run["steps"]["step_2_create_cluster"] = {
        "status": "failed_max_retries", "attempts": 3, "detail": None,
        "message": "boom", "started_at": "t0", "finished_at": "t1", "approved_by": None,
    }
    store.save_run("NISCK-10", run)

    run = orchestrator.reset_step("NISCK-10", "step_2_create_cluster")
    assert run["steps"]["step_2_create_cluster"]["status"] == "not_started"
    assert run["steps"]["step_2_create_cluster"]["attempts"] == 0

    with pytest.raises(KeyError):
        orchestrator.reset_step("NISCK-10", "not_a_real_step")
