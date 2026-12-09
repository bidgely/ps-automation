"""Client for Bidgely's NA2 data-server (naapi2-external.bidgely.com).

AUTH (confirmed against a real call): the token goes as an access_token
QUERY PARAMETER on every request - e.g.
    GET /entities/cluster/{clusterId}/configs?access_token={token}
NOT an Authorization: Bearer header. An earlier draft of this client got
this wrong (Bearer header) before a real example corrected it - if you see
"Bearer" anywhere in old logs/code, that version was never actually
compatible with the real API.

PATH SHAPE - the "/2.1/" version prefix is INCONSISTENT across endpoints,
confirmed by two real examples that disagree with each other:
    GET /entities/cluster/{clusterId}/configs?access_token=...        (NO /2.1/)
    GET /2.1/ab-experiment/pilot/{pilotId}?access_token=...           (HAS /2.1/)
So get_pilot_clusters() and get_cluster_configs() below are each confirmed
against a real call, with their prefix set accordingly per that evidence -
do NOT assume one implies the other for any new endpoint added later.

create_cluster()'s add-cluster call and BOTH map_cluster() endpoints
(get_utility_cluster_mappings, map_cluster's POST) are STILL UNVERIFIED
GUESSES - neither their prefix nor their path segments have been confirmed
by a real call the way the two endpoints above have. Given the prefix has
already flipped once, assume nothing about these until each has its own
real confirmed example.

AUTH IS ALSO INCONSISTENT PER ENDPOINT, not just the version prefix -
confirmed by a real mapping script that uses "Authorization: Bearer
{token}" as a HEADER, while get_pilot_clusters/get_cluster_configs are
confirmed to use access_token as a QUERY PARAM. Both are real, for
different endpoints. _request() below takes an explicit auth="query" or
auth="header" argument per call - there is no safe default to assume for
an endpoint that hasn't been confirmed either way yet.

map_cluster()'s POST is NOW CONFIRMED, from a real script
(nisc_cluster_mapping_mtemc_uat.sh):
    curl -H "Authorization: Bearer {token}" -H "Content-Type: application/json" \
      -X POST -d '{"utilityId": "...", "pilotId": 10068, "clusterId": "..."}' \
      {data-server-url}/1.0/UtilityClusters/clusters/
Note: "/1.0/" (not "/2.1/"), "UtilityClusters" (PascalCase, not kebab),
trailing slash, Bearer header auth, and the payload field names
(utilityId/pilotId/clusterId) match what was already guessed.

get_utility_cluster_mappings() (the precheck GET before mapping) has NO
confirmed equivalent - the real script above has no precheck at all, it
just POSTs directly. The earlier guessed GET path 404's for real. Rather
than keep guessing a path that may not even exist, this precheck is now
best-effort: if it fails, map_cluster() proceeds with a warning instead of
blocking the whole step. Ask Hemant whether a real GET-existing-mappings
endpoint exists before trusting this precheck for anything.

clusterReference naming convention - IMPORTANT, confirmed from real data:
it is NOT simply the Jira ticket key. Real examples from pilot 10068:
"nisc_82Wellsboro", "NISCk_43_Bartlettec", "NISCK_59_COMO", "NISC_46" -
inconsistent casing, sometimes with a descriptive name suffix, sometimes
not. core/intake.py's check_duplicates() "is this my own cluster, resuming
after a restart" check currently assumes an EXACT match against the raw
ticket key - that assumption is WRONG per this real data, and needs
revisiting (exact convention to use for new clusters is still an open
question for Hemant to confirm) before this is trusted in a live run.

dry_run=True (the default on every write method) never calls the real
POST - it returns what WOULD be sent, so exercising this against real
ticket data stays safe even with these paths unconfirmed, as long as
dry_run stays True.
"""
import requests

from .. import settings
from .. import store


class DataServerError(Exception):
    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class DataServerClient:
    def __init__(self, base_url=None, session=None):
        self.base_url = (base_url or settings.DATA_SERVER_URL).rstrip("/")
        self.session = session or requests.Session()

    def _token(self):
        token = store.get_post_token()
        if not token:
            raise DataServerError(
                "No NA2 token saved - save a fresh token in the NISC tab first."
            )
        return token

    def _request(self, method, path, params=None, auth="query", **kwargs):
        """auth="query" sends access_token as a query param (confirmed for
        get_pilot_clusters/get_cluster_configs). auth="header" sends
        Authorization: Bearer {token} instead (confirmed for map_cluster's
        POST). There is no safe default for an endpoint whose auth style
        hasn't been confirmed by a real call - callers must say which."""
        params = dict(params or {})
        headers = kwargs.pop("headers", {}) or {}
        token = self._token()
        if auth == "query":
            params["access_token"] = token
        elif auth == "header":
            headers["Authorization"] = f"Bearer {token}"
        else:
            raise ValueError(f"unknown auth style: {auth!r}")

        url = f"{self.base_url}{path}"
        resp = self.session.request(method, url, params=params, headers=headers, timeout=20, **kwargs)
        if resp.status_code == 401:
            raise DataServerError(
                "NA2 token rejected (401) - it may be expired. Save a fresh token.",
                401, resp.text,
            )
        if not resp.ok:
            raise DataServerError(f"{method} {path} failed: {resp.status_code}", resp.status_code, resp.text)
        return resp.json() if resp.content else {}

    # ---- Cluster configs - CONFIRMED path shape ---------------------------
    def get_cluster_configs(self, cluster_id):
        return self._request("GET", f"/entities/cluster/{cluster_id}/configs")

    # ---- Step 2: cluster create --------------------------------------
    # get_pilot_clusters' path IS confirmed (real call: /2.1/ab-experiment/
    # pilot/10068?access_token=...). create_cluster()'s add-cluster POST
    # below is NOT confirmed - same resource family, but don't assume it
    # shares the same path shape without its own real example.
    def get_pilot_clusters(self, pilot_id=None):
        pilot_id = pilot_id or settings.PILOT_ID
        response = self._request("GET", f"/2.1/ab-experiment/pilot/{pilot_id}")
        # Real confirmed shape: {"requestId": ..., "payload": [{"experimentId":
        # ..., "clusters": [...]}], "error": null} - NOT a flat array, which
        # was the original (wrong) assumption. Flatten clusters across every
        # experiment entry in payload - pilot 10068 has had exactly one in
        # every real example seen, but this handles more than one defensively
        # rather than assuming payload[0] is always safe to index.
        clusters = []
        for experiment in response.get("payload", []):
            clusters.extend(experiment.get("clusters", []))
        return clusters

    def find_cluster_by_name(self, cluster_name, pilot_id=None):
        """Case/whitespace-insensitive match, for the idempotency precheck -
        reusing an existing clusterId instead of creating a duplicate."""
        clusters = self.get_pilot_clusters(pilot_id)
        name_norm = cluster_name.strip().lower().replace(" ", "")
        for c in clusters:
            if c.get("clusterName", "").strip().lower().replace(" ", "") == name_norm:
                return c
        return None

    def create_cluster(self, cluster_name, cluster_reference, dry_run=True):
        existing = self.find_cluster_by_name(cluster_name)
        if existing:
            return {"status": "exists", "cluster": existing}

        payload = {
            "clusterName": cluster_name,
            "clusterReference": cluster_reference,
            "experimentId": settings.EXPERIMENT_ID,
            "control": False,
            "paper": False,
            "sms": False,
            "email": True,
            "clusterCategory": "PHYSICAL",
        }
        if dry_run:
            return {"status": "dry_run", "would_post": payload}

        # UNVERIFIED path - guessed to share get_pilot_clusters' /2.1/
        # prefix and resource name, but that's exactly the kind of
        # assumption the configs-vs-pilot inconsistency just disproved.
        # Confirm with a real call before trusting this in a live run.
        result = self._request("POST", "/2.1/ab-experiment/add-cluster", json=payload)
        return {"status": "created", "cluster": result}

    # ---- Step 3: map cluster to utility ---------------------------------
    # get_utility_cluster_mappings has NO confirmed real equivalent - the
    # real mapping script has no precheck at all. This 404s against real
    # NA2; kept only so map_cluster can try it and gracefully degrade
    # rather than assuming it works. Do not trust this path.
    def get_utility_cluster_mappings(self, pilot_id=None):
        pilot_id = pilot_id or settings.PILOT_ID
        return self._request("GET", f"/2.1/utility-clusters/clusters/pilot/{pilot_id}")

    def map_cluster(self, utility_id, cluster_id, pilot_id=None, dry_run=True):
        pilot_id = pilot_id or settings.PILOT_ID

        precheck_skipped_reason = None
        try:
            existing = self.get_utility_cluster_mappings(pilot_id)
            for m in existing:
                if m.get("utilityId") == utility_id:
                    if m.get("clusterId") == cluster_id:
                        return {"status": "exists", "mapping": m}
                    return {"status": "conflict", "existing_mapping": m}
        except DataServerError as e:
            # No confirmed GET for this - degrade rather than block the
            # whole step on an endpoint that may not even exist. The real
            # mapping script has no precheck either.
            precheck_skipped_reason = str(e)

        payload = {"utilityId": utility_id, "pilotId": pilot_id, "clusterId": cluster_id}
        if dry_run:
            result = {"status": "dry_run", "would_post": payload}
            if precheck_skipped_reason:
                result["precheck_skipped"] = precheck_skipped_reason
            return result

        # CONFIRMED real path, from nisc_cluster_mapping_mtemc_uat.sh:
        # /1.0/UtilityClusters/clusters/ (trailing slash), Bearer header auth.
        result = self._request(
            "POST", "/1.0/UtilityClusters/clusters/", auth="header", json=payload
        )
        response = {"status": "mapped", "result": result}
        if precheck_skipped_reason:
            response["precheck_skipped"] = precheck_skipped_reason
        return response
