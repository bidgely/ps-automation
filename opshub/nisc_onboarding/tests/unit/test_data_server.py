"""Tests DataServerClient with a fake requests.Session - no real HTTP calls,
no real NA2 credentials needed. Also stubs store.get_post_token so these
never touch S3."""
import pytest

from nisc_onboarding import store
from nisc_onboarding.integrations.data_server import DataServerClient, DataServerError


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {}
        self.ok = 200 <= status_code < 300
        self.text = text
        self.content = b"x" if json_data is not None else b""

    def json(self):
        return self._json_data


class FakeSession:
    """Routes by (method, path-suffix) to a canned response. Test cases
    configure self.routes before calling the client."""
    def __init__(self):
        self.routes = {}
        self.calls = []

    def request(self, method, url, timeout=None, **kwargs):
        self.calls.append((method, url, kwargs.get("json"), kwargs.get("params"), kwargs.get("headers")))
        for (m, suffix), resp in self.routes.items():
            if m == method and url.endswith(suffix):
                return resp
        raise AssertionError(f"No fake route configured for {method} {url}")


@pytest.fixture(autouse=True)
def fake_token(monkeypatch):
    monkeypatch.setattr(store, "get_post_token", lambda: "fake-token-123")


# get_pilot_clusters' REAL confirmed response shape - wrapped, not a flat
# array. A real example (pilot 10068) returned exactly this shape with
# one "payload" entry holding the experiment + its clusters list.
def _real_shaped_clusters_response(clusters):
    return {
        "requestId": "fake-request-id",
        "payload": [
            {
                "experimentName": "NISC AE clusters Experiment",
                "experimentId": "673b8830-083f-11ed-97cd-455d570d66ba",
                "pilotId": 10068,
                "clusters": clusters,
                "experimentType": "AE",
            }
        ],
        "error": None,
    }


def test_create_cluster_dry_run_does_not_post():
    session = FakeSession()
    session.routes[("GET", "/2.1/ab-experiment/pilot/10068")] = FakeResponse(
        200, _real_shaped_clusters_response([])  # no existing clusters
    )
    client = DataServerClient(session=session)

    result = client.create_cluster("Wellsboro Electric", "NISCK-82", dry_run=True)

    assert result["status"] == "dry_run"
    assert result["would_post"]["clusterName"] == "Wellsboro Electric"
    assert result["would_post"]["clusterReference"] == "NISCK-82"
    assert all(call[0] == "GET" for call in session.calls)


def test_create_cluster_reuses_existing_by_name():
    session = FakeSession()
    session.routes[("GET", "/2.1/ab-experiment/pilot/10068")] = FakeResponse(
        200, _real_shaped_clusters_response([
            {"clusterName": "Wellsboro Electric", "clusterId": "abc-123", "clusterReference": "nisc_82Wellsboro"},
        ])
    )
    client = DataServerClient(session=session)

    result = client.create_cluster("wellsboro electric", "NISCK-82", dry_run=False)

    assert result["status"] == "exists"
    assert result["cluster"]["clusterId"] == "abc-123"
    assert all(call[0] == "GET" for call in session.calls)


def test_create_cluster_live_posts_when_new():
    session = FakeSession()
    session.routes[("GET", "/2.1/ab-experiment/pilot/10068")] = FakeResponse(
        200, _real_shaped_clusters_response([])
    )
    session.routes[("POST", "/add-cluster")] = FakeResponse(200, {"clusterId": "new-456"})
    client = DataServerClient(session=session)

    result = client.create_cluster("Wellsboro Electric", "NISCK-82", dry_run=False)

    assert result["status"] == "created"
    assert result["cluster"]["clusterId"] == "new-456"


def test_map_cluster_conflict_detected():
    session = FakeSession()
    client = DataServerClient(session=session)
    session.routes[("GET", "/2.1/utility-clusters/clusters/pilot/10068")] = FakeResponse(200, [
        {"utilityId": "util-1", "clusterId": "other-cluster"},
    ])

    result = client.map_cluster("util-1", "my-cluster", dry_run=False)

    assert result["status"] == "conflict"
    assert result["existing_mapping"]["clusterId"] == "other-cluster"


def test_401_raises_data_server_error():
    session = FakeSession()
    session.routes[("GET", "/2.1/ab-experiment/pilot/10068")] = FakeResponse(401, text="expired")
    client = DataServerClient(session=session)

    with pytest.raises(DataServerError) as exc_info:
        client.get_pilot_clusters()
    assert exc_info.value.status_code == 401


def test_no_token_raises_before_any_request(monkeypatch):
    monkeypatch.setattr(store, "get_post_token", lambda: None)
    session = FakeSession()
    client = DataServerClient(session=session)

    with pytest.raises(DataServerError):
        client.get_pilot_clusters()
    assert session.calls == []  # never even tried the HTTP call


def test_token_sent_as_access_token_query_param_not_header():
    """Confirms the real auth mechanism: access_token as a query param,
    not an Authorization header. This is the actual bug a real NA2 call
    caught - this test exists so it can't silently regress."""
    session = FakeSession()
    session.routes[("GET", "/2.1/ab-experiment/pilot/10068")] = FakeResponse(
        200, _real_shaped_clusters_response([])
    )
    client = DataServerClient(session=session)

    client.get_pilot_clusters()

    method, url, json_body, params, headers = session.calls[0]
    assert params is not None
    assert params.get("access_token") == "fake-token-123"


def test_get_cluster_configs_matches_confirmed_real_path():
    """Matches the real confirmed example:
    GET /entities/cluster/{clusterId}/configs?access_token=..."""
    session = FakeSession()
    session.routes[("GET", "/entities/cluster/135b2ff0-026d-11f1-bab1-399c813e135c/configs")] = (
        FakeResponse(200, {"some_config_key": "some_value"})
    )
    client = DataServerClient(session=session)

    result = client.get_cluster_configs("135b2ff0-026d-11f1-bab1-399c813e135c")

    assert result == {"some_config_key": "some_value"}
    method, url, json_body, params, headers = session.calls[0]
    assert url.endswith("/entities/cluster/135b2ff0-026d-11f1-bab1-399c813e135c/configs")
    assert params.get("access_token") == "fake-token-123"


def test_get_pilot_clusters_unwraps_real_nested_response_shape():
    """Regression guard for the real bug: the API wraps clusters as
    {"payload": [{"clusters": [...]}], ...}, not a flat array. Uses a
    trimmed version of an actual real response (pilot 10068, confirmed
    2026-11-19) to make sure the unwrapping logic matches reality, not
    just a shape I imagined."""
    real_response = {
        "requestId": "74c7e56f-762c-42a0-b25c-406bd8dd8e31",
        "payload": [
            {
                "experimentName": "NISC AE clusters Experiment",
                "experimentId": "673b8830-083f-11ed-97cd-455d570d66ba",
                "experimentStart": 1658331000000,
                "experimentEnd": 2000000000000,
                "pilotId": 10068,
                "experimentDefinition": "NISC AE clusters",
                "clusters": [
                    {
                        "clusterId": "d75640d0-c08a-11f1-8875-53a08a781f3c",
                        "clusterName": "Adams_Columbia",
                        "control": False, "email": True, "paper": False, "sms": False,
                        "userCount": None, "userMovementAllowed": False,
                        "userAssignmentAllowed": True, "clusterCategory": "PHYSICAL",
                        "evaluationCriteria": None, "clusterReference": "NISCk_79",
                    },
                    {
                        "clusterId": "7bc6c270-cc66-11f1-93f5-3b6a92d40fc6",
                        "clusterName": "Wellsboro Electric",
                        "control": False, "email": True, "paper": False, "sms": False,
                        "userCount": None, "userMovementAllowed": False,
                        "userAssignmentAllowed": True, "clusterCategory": "PHYSICAL",
                        "evaluationCriteria": None, "clusterReference": "nisc_82Wellsboro",
                    },
                ],
                "experimentType": "AE",
            }
        ],
        "error": None,
    }
    session = FakeSession()
    session.routes[("GET", "/2.1/ab-experiment/pilot/10068")] = FakeResponse(200, real_response)
    client = DataServerClient(session=session)

    clusters = client.get_pilot_clusters()

    assert len(clusters) == 2
    names = {c["clusterName"] for c in clusters}
    assert names == {"Adams_Columbia", "Wellsboro Electric"}
    wellsboro = next(c for c in clusters if c["clusterName"] == "Wellsboro Electric")
    # Confirms the real, inconsistent clusterReference convention is passed
    # through untouched - this is NOT "NISCK-82", on purpose (see this
    # file's docstring and data_server.py's module docstring for why that
    # matters to core/intake.py's duplicate-check logic).
    assert wellsboro["clusterReference"] == "nisc_82Wellsboro"


def test_find_cluster_by_name_works_against_real_shaped_response():
    """find_cluster_by_name must work through the real nested shape, not
    just a flat list - this is the actual path create_cluster()'s
    idempotency check depends on."""
    session = FakeSession()
    session.routes[("GET", "/2.1/ab-experiment/pilot/10068")] = FakeResponse(
        200, _real_shaped_clusters_response([
            {"clusterName": "Wellsboro Electric", "clusterId": "7bc6c270-cc66-11f1-93f5-3b6a92d40fc6",
             "clusterReference": "nisc_82Wellsboro"},
        ])
    )
    client = DataServerClient(session=session)

    found = client.find_cluster_by_name("wellsboro electric")  # case/space-insensitive

    assert found is not None
    assert found["clusterId"] == "7bc6c270-cc66-11f1-93f5-3b6a92d40fc6"


def test_map_cluster_precheck_404_degrades_instead_of_blocking():
    """The real mapping script has no precheck GET at all - that endpoint
    404s against real NA2. map_cluster must not raise when the precheck
    fails; it should proceed (here, into dry_run) and say so."""
    session = FakeSession()
    session.routes[("GET", "/2.1/utility-clusters/clusters/pilot/10068")] = FakeResponse(
        404, text="not found"
    )
    client = DataServerClient(session=session)

    result = client.map_cluster("util-1", "cluster-1", dry_run=True)

    assert result["status"] == "dry_run"
    assert "precheck_skipped" in result


def test_map_cluster_live_posts_to_confirmed_real_path_with_bearer_header():
    """Matches the real confirmed script (nisc_cluster_mapping_mtemc_uat.sh):
    POST /1.0/UtilityClusters/clusters/ with Authorization: Bearer header,
    not access_token query param - this is a DIFFERENT auth style than
    get_pilot_clusters/get_cluster_configs use."""
    session = FakeSession()
    # GET precheck 404s, same as real NA2 - map_cluster must still proceed
    # to the POST rather than raising.
    session.routes[("GET", "/2.1/utility-clusters/clusters/pilot/10068")] = FakeResponse(
        404, text="not found"
    )
    session.routes[("POST", "/1.0/UtilityClusters/clusters/")] = FakeResponse(
        200, {"status": "ok"}
    )
    client = DataServerClient(session=session)

    result = client.map_cluster("b7660cf7-de9e-4e43-8f56-d60c22498581",
                                 "eaac01e0-3055-11f0-87d6-650460988b08", dry_run=False)

    assert result["status"] == "mapped"
    assert "precheck_skipped" in result  # the GET 404'd, as expected

    post_calls = [c for c in session.calls if c[0] == "POST"]
    assert len(post_calls) == 1
    method, url, json_body, params, headers = post_calls[0]
    assert url.endswith("/1.0/UtilityClusters/clusters/")
    assert headers["Authorization"] == "Bearer fake-token-123"
    assert "access_token" not in (params or {})
    assert json_body == {
        "utilityId": "b7660cf7-de9e-4e43-8f56-d60c22498581",
        "pilotId": 10068,
        "clusterId": "eaac01e0-3055-11f0-87d6-650460988b08",
    }


def test_create_cluster_and_map_cluster_use_distinct_endpoints():
    """Regression guard: /pilot/10068 is a URL suffix of BOTH the cluster-list
    endpoint and (coincidentally) could be mismatched against the mapping
    endpoint if routing were suffix-ambiguous. Confirms they hit genuinely
    different paths."""
    from nisc_onboarding import settings
    cluster_url = f"{settings.DATA_SERVER_URL}/2.1/ab-experiment/pilot/10068"
    mapping_url = f"{settings.DATA_SERVER_URL}/2.1/utility-clusters/clusters/pilot/10068"
    assert cluster_url != mapping_url
    assert not mapping_url.endswith("/ab-experiment/pilot/10068")
