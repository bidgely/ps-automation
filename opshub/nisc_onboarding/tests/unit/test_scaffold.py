"""Tests the real server.app with the NISC routes registered, but stubs out
store.py's S3 calls so this never touches real AWS or needs credentials."""
import pytest


@pytest.fixture
def client(monkeypatch):
    import os
    os.environ["OPSHUB_LOCAL_NO_AUTH"] = "1"
    from server import app  # the real Ops Hub app, with NISC routes registered
    app.config["TESTING"] = True

    from nisc_onboarding import store
    fake_tickets = []

    def fake_load_tickets():
        return fake_tickets

    def fake_save_ticket(key, data):
        record = dict(data)
        record["key"] = key
        for i, t in enumerate(fake_tickets):
            if t.get("key") == key:
                fake_tickets[i] = record
                break
        else:
            fake_tickets.append(record)
        return record

    def fake_get_ticket(key):
        return next((t for t in fake_tickets if t.get("key") == key), None)

    monkeypatch.setattr(store, "load_tickets", fake_load_tickets)
    monkeypatch.setattr(store, "save_ticket", fake_save_ticket)
    monkeypatch.setattr(store, "get_ticket", fake_get_ticket)
    # No NA2 token saved in this fixture -> DataServerClient._token() raises
    # DataServerError, which the parse routes already catch and treat as
    # "duplicate check skipped" rather than blocking intake. Patching this
    # (instead of leaving get_post_token to hit the real get_s3_client, which
    # isn't wired in this fake server) keeps these tests about intake/parsing
    # only, not NA2 connectivity.
    monkeypatch.setattr(store, "get_post_token", lambda: None)

    with app.test_client() as c:
        yield c


def test_list_tickets_starts_empty(client):
    resp = client.get("/api/nisc/tickets")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "ok"
    assert data["tickets"] == []


def test_parse_ticket_blocked_on_missing_field(client):
    resp = client.post("/api/nisc/tickets/TEST-1/parse", json={
        "description": "Member utility Name : Test Co\nState : Texas",
        "summary": "",
    })
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "ok"
    assert data["ticket"]["intake_passed"] is False
    assert "utility_id" in data["ticket"]["missing_fields"]
    assert data["comment_if_blocked"] is not None


def test_parse_ticket_then_appears_in_list(client):
    client.post("/api/nisc/tickets/TEST-2/parse", json={
        "description": (
            "Member utility Name : Wellsboro Electric\n"
            "Member utility Id : 2978f913-9fa2-4713-9ccc-a1fecdeeeae6\n"
            "CX Live date: November 16, 2026\n"
            "State : Pennsylvania\n"
            "Number of Users : 5,109\n"
            "Meter type : AMI\n"
            "TimeZone : Eastern\n"
            "Historical Files location : /Historic/wellsboroelectric/202610151439/\n"
        ),
        "summary": "",
    })
    resp = client.get("/api/nisc/tickets/TEST-2")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ticket"]["intake_passed"] is True
    assert data["ticket"]["config"]["member_name"] == "Wellsboro Electric"
