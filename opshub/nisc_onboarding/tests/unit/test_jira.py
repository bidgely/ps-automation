"""Tests JiraClient with a fake requests.Session - no real HTTP calls.
Uses real field shapes confirmed from a live JQL query against NISCK
(2026-11-29): status.name literally is "Phase N", statusCategory.name
distinguishes Done from active."""
import pytest

from nisc_onboarding import settings
from nisc_onboarding.integrations.jira import JiraClient, JiraError, extract_description_text


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {}
        self.ok = 200 <= status_code < 300
        self.text = text

    def json(self):
        return self._json_data


class FakeSession:
    def __init__(self):
        self.routes = {}
        self.calls = []

    def get(self, url, auth=None, headers=None, params=None, timeout=None):
        self.calls.append((url, auth, params))
        for suffix, resp in self.routes.items():
            if url.endswith(suffix):
                return resp
        raise AssertionError(f"No fake route for GET {url}")

    def post(self, url, auth=None, headers=None, json=None, timeout=None):
        self.calls.append((url, auth, json))
        for suffix, resp in self.routes.items():
            if url.endswith(suffix):
                return resp
        raise AssertionError(f"No fake route for POST {url}")


@pytest.fixture(autouse=True)
def fake_creds(monkeypatch):
    monkeypatch.setattr(settings, "JIRA_EMAIL", "hemant@bidgely.com")
    monkeypatch.setattr(settings, "JIRA_API_TOKEN", "fake-api-token")


# Trimmed but real-shaped fixture, from the actual live query.
REAL_ACTIVE_ISSUES = [
    {"id": "401489", "key": "NISCK-63", "fields": {
        "summary": "NISC Sam Houston New Member onboarding -UPDATE LIVE DATE TBD",
        "status": {"name": "Phase 8", "statusCategory": {"name": "In Progress"}},
        "assignee": {"displayName": "Chaitanya Kumar Thulasi"},
    }},
    {"id": "424424", "key": "NISCK-86", "fields": {
        "summary": "NISC | Kerrville PUB | New member Onboarding | CX ONLY Live Date December 7, 2026",
        "status": {"name": "Phase 1", "statusCategory": {"name": "To Do"}},
        "assignee": {"displayName": "Pavan Kumar Shetty"},
    }},
    {"id": "404172", "key": "NISCK-66", "fields": {
        "summary": "AWB+EV | Adams-Columbia Electric Co-op",
        "status": {"name": "Phase 2", "statusCategory": {"name": "In Progress"}},
        "assignee": {"displayName": "Sanjay Guha"},
    }},
]


def test_uses_basic_auth_with_email_and_token():
    session = FakeSession()
    session.routes["/rest/api/2/search"] = FakeResponse(200, {"issues": REAL_ACTIVE_ISSUES})
    client = JiraClient(session=session)

    client.poll_active_nisck_tickets()

    url, auth, params = session.calls[0]
    assert auth == ("hemant@bidgely.com", "fake-api-token")
    assert "statusCategory != Done" in params["jql"]
    assert params["jql"].startswith("project = NISCK")


def test_no_credentials_raises_before_any_request(monkeypatch):
    monkeypatch.setattr(settings, "JIRA_EMAIL", None)
    monkeypatch.setattr(settings, "JIRA_API_TOKEN", None)
    session = FakeSession()
    client = JiraClient(session=session)

    with pytest.raises(JiraError):
        client.poll_active_nisck_tickets()
    assert session.calls == []


def test_poll_active_returns_real_shaped_issues():
    session = FakeSession()
    session.routes["/rest/api/2/search"] = FakeResponse(200, {"issues": REAL_ACTIVE_ISSUES})
    client = JiraClient(session=session)

    issues = client.poll_active_nisck_tickets()

    assert len(issues) == 3
    keys = [i["key"] for i in issues]
    assert keys == ["NISCK-63", "NISCK-86", "NISCK-66"]
    assert issues[0]["fields"]["status"]["name"] == "Phase 8"


def test_401_raises_jira_error():
    session = FakeSession()
    session.routes["/rest/api/2/search"] = FakeResponse(401, text="unauthorized")
    client = JiraClient(session=session)

    with pytest.raises(JiraError) as exc_info:
        client.poll_active_nisck_tickets()
    assert exc_info.value.status_code == 401


def test_extract_description_text_handles_plain_string():
    assert extract_description_text("Member utility Name : Test Co") == "Member utility Name : Test Co"


def test_extract_description_text_handles_adf_dict():
    adf = {
        "type": "doc", "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Member utility Name : Test Co"}]},
            {"type": "paragraph", "content": [{"type": "text", "text": "State : Texas"}]},
        ],
    }
    result = extract_description_text(adf)
    assert "Member utility Name : Test Co" in result
    assert "State : Texas" in result


def test_extract_description_text_handles_none():
    assert extract_description_text(None) == ""
