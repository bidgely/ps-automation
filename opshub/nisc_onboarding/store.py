"""S3-backed storage for NISC onboarding docs (tickets, later: runs, configs).

Deliberately mirrors server.py's own _load_run_log / _save_run_log shape
(plain get_object/put_object, same ClientError/NoSuchKey handling, a
threading.Lock per doc type) rather than the ETag-conditional-write design
from an earlier draft — this is simpler, and matches how the rest of this
app already treats S3-as-a-database for a single-pod deployment.

get_s3_client is imported lazily (inside each function, not at module load
time) because nisc_onboarding is itself imported FROM server.py - importing
server at module level here would be a circular import. By the time any of
these functions actually runs (a real HTTP request), server.py has already
finished loading, so the lazy import resolves fine.
"""
import json
import threading
from datetime import datetime, timezone
from typing import Optional

from botocore.exceptions import ClientError

NISC_S3_BUCKET = "bidgely-support-ps"
NISC_S3_PREFIX = "opshub/nisc_onboarding/"

_locks = {}
_locks_guard = threading.Lock()


def _lock_for(doc_type: str) -> threading.Lock:
    with _locks_guard:
        if doc_type not in _locks:
            _locks[doc_type] = threading.Lock()
        return _locks[doc_type]


def _key_for(doc_type: str) -> str:
    # One JSON file per doc_type for now (tickets.json, runs.json, ...),
    # matching run_log.json's single-file-per-concern shape. If the tickets
    # list grows large enough that this gets slow, split into per-ticket
    # keys later (tickets/<key>.json) - not needed yet at NISC's volume.
    return f"{NISC_S3_PREFIX}{doc_type}.json"


def _load(doc_type: str) -> list:
    from server import get_s3_client  # lazy - see module docstring
    try:
        s3 = get_s3_client()
        obj = s3.get_object(Bucket=NISC_S3_BUCKET, Key=_key_for(doc_type))
        return json.loads(obj["Body"].read())
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return []  # nothing written yet - not an error
        raise


def _save(doc_type: str, entries: list) -> None:
    from server import get_s3_client  # lazy - see module docstring
    s3 = get_s3_client()
    s3.put_object(
        Bucket=NISC_S3_BUCKET,
        Key=_key_for(doc_type),
        Body=json.dumps(entries, default=str).encode("utf-8"),
        ContentType="application/json",
    )


def load_tickets() -> list:
    return _load("tickets")


def save_ticket(key: str, data: dict) -> dict:
    """Upserts one ticket's record by its Jira key."""
    with _lock_for("tickets"):
        tickets = _load("tickets")
        record = dict(data)
        record["key"] = key
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        for i, t in enumerate(tickets):
            if t.get("key") == key:
                tickets[i] = record
                break
        else:
            tickets.append(record)
        _save("tickets", tickets)
    return record


def get_ticket(key: str) -> Optional[dict]:
    for t in load_tickets():
        if t.get("key") == key:
            return t
    return None


# ---- NA2 POST token ------------------------------------------------------
# Same UX pattern as the HER Revocation tab's token (per the PRD): the
# engineer pastes a fresh token into the NISC tab; it's stored here
# (one S3 object, not per-ticket) and never returned by any GET endpoint -
# only written and read internally by data_server.py.
TOKEN_DOC_TYPE = "post_token"
TOKEN_KEY = "current"


def set_post_token(token: str) -> None:
    _save(TOKEN_DOC_TYPE, {TOKEN_KEY: token, "saved_at": datetime.now(timezone.utc).isoformat()})


def get_post_token() -> Optional[str]:
    data = _load(TOKEN_DOC_TYPE)
    # _load returns [] when nothing's been saved yet (matches the list-shaped
    # convention of every other doc type here); treat that as "no token".
    if isinstance(data, dict):
        return data.get(TOKEN_KEY)
    return None


# ---- Orchestrator: per-ticket run state -----------------------------------
# Same one-JSON-file-per-doc_type convention as tickets.json above (runs.json
# holds a list of run dicts, one per ticket_key). See core/orchestrator.py
# for what a run dict looks like and how it's advanced.
def load_runs() -> list:
    return _load("runs")


def get_run(ticket_key: str) -> Optional[dict]:
    for r in load_runs():
        if r.get("ticket_key") == ticket_key:
            return r
    return None


def save_run(ticket_key: str, data: dict) -> dict:
    with _lock_for("runs"):
        runs = _load("runs")
        record = dict(data)
        record["ticket_key"] = ticket_key
        for i, r in enumerate(runs):
            if r.get("ticket_key") == ticket_key:
                runs[i] = record
                break
        else:
            runs.append(record)
        _save("runs", runs)
    return record


# ---- Orchestrator: global kill switch --------------------------------------
# One S3 object, like the POST token above. When active, orchestrator.
# advance_run() refuses to execute any step for ANY ticket - a single global
# stop, independent of any one run's state.
KILL_SWITCH_DOC_TYPE = "kill_switch"


def get_kill_switch() -> dict:
    data = _load(KILL_SWITCH_DOC_TYPE)
    if isinstance(data, dict) and data:
        return data
    return {"active": False, "set_by": None, "set_at": None, "reason": None}


def set_kill_switch(active: bool, set_by: str, reason: Optional[str] = None) -> dict:
    record = {
        "active": bool(active),
        "set_by": set_by,
        "set_at": datetime.now(timezone.utc).isoformat(),
        "reason": reason,
    }
    _save(KILL_SWITCH_DOC_TYPE, record)
    return record
