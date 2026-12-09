"""Smoke-tests the orchestrator's HTTP routes through the real Flask app
(same pattern as test_scaffold.py) - catches wiring bugs unit tests on
orchestrator.py alone wouldn't (wrong route path, bad jsonify shape, etc)."""
import pytest


@pytest.fixture
def client(monkeypatch):
    import os
    os.environ["OPSHUB_LOCAL_NO_AUTH"] = "1"
    from server import app
    app.config["TESTING"] = True

    from nisc_onboarding import store
    tickets, runs = {}, {}
    kill = {"active": False, "set_by": None, "set_at": None, "reason": None}

    monkeypatch.setattr(store, "get_ticket", lambda k: tickets.get(k))

    def save_ticket(k, data):
        rec = dict(data)
        rec["key"] = k
        tickets[k] = rec
        return rec

    monkeypatch.setattr(store, "save_ticket", save_ticket)
    monkeypatch.setattr(store, "get_run", lambda k: runs.get(k))

    def save_run(k, data):
        rec = dict(data)
        rec["ticket_key"] = k
        runs[k] = rec
        return rec

    monkeypatch.setattr(store, "save_run", save_run)
    monkeypatch.setattr(store, "load_runs", lambda: list(runs.values()))
    monkeypatch.setattr(store, "get_kill_switch", lambda: dict(kill))

    def set_kill_switch(active, set_by, reason=None):
        kill.update({"active": active, "set_by": set_by, "reason": reason})
        return dict(kill)

    monkeypatch.setattr(store, "set_kill_switch", set_kill_switch)
    monkeypatch.setattr(store, "get_post_token", lambda: "fake-token")

    with app.test_client() as c:
        yield c, tickets


def test_get_run_for_unparsed_ticket_creates_blank_run(client):
    c, _ = client
    resp = c.get("/api/nisc/tickets/NISCK-200/run")
    assert resp.status_code == 200
    run = resp.get_json()["run"]
    assert run["ticket_key"] == "NISCK-200"
    assert run["status"] == "not_started"
    assert set(run["steps"].keys()) == {
        "step_1_intake", "step_2_create_cluster", "step_3_map_cluster", "step_4_config_diff",
    }


def test_advance_route_blocks_unparsed_ticket(client):
    c, _ = client
    resp = c.post("/api/nisc/tickets/NISCK-201/run/advance", json={})
    assert resp.status_code == 200
    run = resp.get_json()["run"]
    assert run["steps"]["step_1_intake"]["status"] == "blocked"


def test_advance_route_succeeds_step1_for_parsed_ticket(client):
    c, tickets = client
    tickets["NISCK-202"] = {
        "key": "NISCK-202",
        "config": {"member_name": "X", "utility_id": "u-1", "timezone": "America/New_York"},
        "intake_passed": True, "missing_fields": [],
        "duplicate_passed": True, "duplicate_reason": None,
    }
    resp = c.post("/api/nisc/tickets/NISCK-202/run/advance", json={})
    run = resp.get_json()["run"]
    assert run["steps"]["step_1_intake"]["status"] == "succeeded"


def test_kill_switch_routes_round_trip(client):
    c, _ = client
    resp = c.get("/api/nisc/kill-switch")
    assert resp.get_json()["kill_switch"]["active"] is False

    resp = c.post("/api/nisc/kill-switch", json={"active": True, "set_by": "hemant", "reason": "testing"})
    data = resp.get_json()["kill_switch"]
    assert data["active"] is True
    assert data["set_by"] == "hemant"

    resp = c.get("/api/nisc/kill-switch")
    assert resp.get_json()["kill_switch"]["active"] is True


def test_reset_step_route_rejects_unknown_step(client):
    c, tickets = client
    tickets["NISCK-203"] = {"key": "NISCK-203", "config": {}}
    resp = c.post("/api/nisc/tickets/NISCK-203/run/steps/not_a_step/reset", json={})
    assert resp.status_code == 400
    assert resp.get_json()["status"] == "error"
