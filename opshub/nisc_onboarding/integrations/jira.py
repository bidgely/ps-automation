"""Jira client for NISCK board polling.

AUTH: Basic Auth with email + API token, per Atlassian's own documented
standard for Jira Cloud (https://id.atlassian.com/manage-profile/security/api-tokens).
This is public, confirmed Atlassian documentation - NOT a guess the way the
NA2 data-server endpoints were, so it's trusted without needing a real
example first.

Needs NISC_JIRA_EMAIL and NISC_JIRA_API_TOKEN set (env vars) - a personal
or service-account API token generated at the URL above. This is
different from the NA2 POST token: it's a standing credential (set once
via env var), not something an engineer re-pastes daily in the UI.

Confirmed real finding (2026-11-29, via a live JQL query): of all NISCK
tickets, only 7 are not in Phase 9 (Done) right now:
  NISCK-63 (Sam Houston, Phase 8), NISCK-86 (Kerrville PUB, Phase 1) -
    genuine new-member onboardings
  NISCK-66, NISCK-74, NISCK-81, NISCK-73, NISCK-83 - "AWB+EV" add-on
    requests for members already onboarded, NOT new-member onboarding
    runs this tool's step catalog applies to.
This confirms status.name really is "Phase N" as a literal Jira status,
and that the NISCK board mixes onboarding tickets with unrelated AWB/EV
license-addition tickets - the home page needs to show this distinction
honestly rather than imply every board ticket is a run this tool can
process.
"""
import requests

from .. import settings


class JiraError(Exception):
    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class JiraClient:
    def __init__(self, base_url=None, email=None, api_token=None, session=None):
        self.base_url = (base_url or settings.JIRA_BASE_URL).rstrip("/")
        self.email = email or settings.JIRA_EMAIL
        self.api_token = api_token or settings.JIRA_API_TOKEN
        self.session = session or requests.Session()

    def _auth(self):
        if not self.email or not self.api_token:
            raise JiraError(
                "No Jira credentials configured - set NISC_JIRA_EMAIL and "
                "NISC_JIRA_API_TOKEN (see this module's docstring)."
            )
        return (self.email, self.api_token)

    def search(self, jql, fields=None, max_results=100):
        """Runs a JQL search against /rest/api/3/search/jql (the old
        /rest/api/2/search and /rest/api/3/search endpoints are retired -
        see this module's docstring). That endpoint paginates with
        isLast/nextPageToken rather than startAt/total, so this loops
        pages itself; callers still just get back a flat list of issues,
        same as before."""
        fields = fields or ["summary", "status", "assignee", "reporter", "description"]
        issues = []
        next_page_token = None
        while len(issues) < max_results:
            page_size = min(100, max_results - len(issues))
            params = {"jql": jql, "fields": ",".join(fields), "maxResults": page_size}
            if next_page_token:
                params["nextPageToken"] = next_page_token
            resp = self.session.get(
                f"{self.base_url}/rest/api/3/search/jql",
                auth=self._auth(),
                headers={"Accept": "application/json"},
                params=params,
                timeout=15,
            )
            if resp.status_code == 401:
                raise JiraError("Jira auth rejected (401) - check NISC_JIRA_EMAIL / NISC_JIRA_API_TOKEN.", 401, resp.text)
            if not resp.ok:
                raise JiraError(f"Jira search failed: {resp.status_code}", resp.status_code, resp.text)
            data = resp.json()
            issues.extend(data.get("issues", []))
            next_page_token = data.get("nextPageToken")
            if data.get("isLast", True) or not next_page_token:
                break
        return issues

    def get_issue(self, key, fields=None):
        fields = fields or ["summary", "status", "assignee", "reporter", "description", "comment"]
        params = {"fields": ",".join(fields)}
        resp = self.session.get(
            f"{self.base_url}/rest/api/2/issue/{key}",
            auth=self._auth(),
            headers={"Accept": "application/json"},
            params=params,
            timeout=15,
        )
        if resp.status_code == 401:
            raise JiraError("Jira auth rejected (401) - check NISC_JIRA_EMAIL / NISC_JIRA_API_TOKEN.", 401, resp.text)
        if not resp.ok:
            raise JiraError(f"GET issue {key} failed: {resp.status_code}", resp.status_code, resp.text)
        return resp.json()

    def add_comment(self, key, body):
        resp = self.session.post(
            f"{self.base_url}/rest/api/2/issue/{key}/comment",
            auth=self._auth(),
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            json={"body": body},
            timeout=15,
        )
        if not resp.ok:
            raise JiraError(f"Add comment to {key} failed: {resp.status_code}", resp.status_code, resp.text)
        return resp.json()

    def poll_active_nisck_tickets(self):
        """Real confirmed JQL - returns NISCK tickets not yet Done."""
        return self.search("project = NISCK AND statusCategory != Done ORDER BY updated DESC")


def extract_description_text(description_field):
    """Jira's 'description' field can be a plain string (API v2, older
    sites) or an Atlassian Document Format dict (API v2 on newer sites /
    API v3). This handles both - returns plain text, or '' if it can't
    be parsed, rather than guessing."""
    if description_field is None:
        return ""
    if isinstance(description_field, str):
        return description_field
    if isinstance(description_field, dict):
        # Minimal ADF text extraction - walks paragraph/text nodes only.
        out = []
        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "text":
                    out.append(node.get("text", ""))
                for child in node.get("content", []) or []:
                    walk(child)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
        walk(description_field)
        return "\n".join(out)
    return ""
