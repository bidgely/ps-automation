"""
Seasonal Email Trigger — lives next to server.py, like her_revocation.py.

Replaces the manual flow (hand-written script + CSV in a Utils PR under
prod-one-time-scripts/<YYYYMMDD>/, then a manual run of run-script-<env>-ps)
with the Seasonal Email tab in index.html:

    form (pilot ID, season, environment, send date/time in IST, ticket)
      -> user list: Starburst user_meta_data query, or uploaded UUID list
      -> prod-one-time-scripts/<today IST>/<pilotId>_<season>[_n].sh + <pilotId>_<season>[_n].csv
      -> PR on bidgely/Utils, reviewed and merged as today
      -> live DevTools IP (EC2 Name tag) + run-script-<env>-ps Jenkins build
      -> build status and console on the tab, comments on the pilot ticket

server.py wires it in with one call, after admin_or_ps_required and
_get_cross_account_client are defined:

    import seasonal_email
    seasonal_email.register_routes(app, admin_or_ps_required,
                                   get_user=lambda: session['user']['email'],
                                   ec2_client_factory=...)

GitHub, Jenkins and Jira are each optional: with no token configured that step
becomes manual (download the folder / paste the Jenkins parameters / no ticket
comments) and switches to automatic once the token is set.

Local testing: SEASONAL_DRY_RUN=1 stubs Starburst, GitHub, Jira and EC2;
point SEASONAL_JENKINS_URL at local/mock_jenkins.py.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import logging
import os
import random
import re
import shutil
import subprocess
import threading
import time
import uuid as uuidlib
import zipfile
from dataclasses import dataclass, field, asdict
from datetime import datetime, date, time as dtime, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger("opshub.seasonal_email")

IST = ZoneInfo("Asia/Kolkata")
HERE = Path(__file__).resolve().parent


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _flag(name: str) -> bool:
    return _env(name, "0").lower() in ("1", "true", "yes")


# ─── Static configuration ───────────────────────────────────────────────────

EVENT_TYPES = ["WINTER_ALERT", "SUMMER_ALERT"]
SEASON = {"WINTER_ALERT": "winter", "SUMMER_ALERT": "summer"}
EMAIL_PROCESSOR = "SeasonalAlertUserProcessor"
DEVTOOL_SCRIPT = "/opt/bidgely/devToolServices/sh/triggerSeasonalEmail"

TICKET_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
SREINFRA_RE = re.compile(r"^SREINFRA-\d+$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
IPV4_RE = re.compile(r"^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$")

# Keyed by the same codes the HER Revocation tab uses (NA2 / NA / CA / EU).
# Any value can be overridden with SEASONAL_<KEY>_<CODE>, e.g. SEASONAL_AWS_REGION_CA.
ENVIRONMENTS = {
    "NA2": {"script_env": "prod-na-2", "jenkins_job": "run-script-na-2-ps",
            "catalog": "delta_prodna", "aws_region": "us-east-1"},
    "NA":  {"script_env": "prod-na", "jenkins_job": "run-script-na-ps",
            "catalog": "delta_prodna", "aws_region": "us-east-1"},
    "CA":  {"script_env": "prod-ca", "jenkins_job": "run-script-ca-ps",
            "catalog": "delta_prodca", "aws_region": "ca-central-1"},
    "EU":  {"script_env": "prod-eu", "jenkins_job": "run-script-prod-eu-ps",
            "catalog": "delta_prodeu", "aws_region": "eu-central-1"},
}
DEFAULTS = {"devtools_tag": "devtoolservices-od", "run_as": "bprod"}


class ValidationError(Exception):
    """User-facing input problem. Shown on the tab."""


class IntegrationError(Exception):
    """An external system (Starburst, GitHub, Jenkins, Jira, AWS) failed."""


def env_cfg(code: str) -> dict:
    code = (code or "").strip().upper()
    if code not in ENVIRONMENTS:
        raise ValidationError("Choose the environment: NA2, NA, CA or EU.")
    cfg = {**DEFAULTS, **ENVIRONMENTS[code], "code": code}
    for key in list(cfg):
        override = _env(f"SEASONAL_{key.upper()}_{code}")
        if override:
            cfg[key] = override
    cfg["api_token"] = _env(f"SEASONAL_API_TOKEN_{code}")   # optional: overrides the job's saved API_TOKEN
    return cfg


def modes() -> dict:
    """Which steps are automatic. Each switches on when its token is set."""
    dry = _flag("SEASONAL_DRY_RUN")
    return {
        "github": dry or bool(_env("SEASONAL_GITHUB_TOKEN")),
        "jenkins": dry or bool(_env("SEASONAL_JENKINS_TOKEN")),
        "jira": dry or bool(_env("SEASONAL_JIRA_TOKEN")),
    }


SCRIPTS_DIR = lambda: _env("SEASONAL_SCRIPTS_DIR", "prod-one-time-scripts").strip("/")
SREINFRA_ID = lambda: _env("SEASONAL_SREINFRA_ID", "SREINFRA-1234")
MAX_ROWS_PER_FILE = lambda: int(_env("SEASONAL_MAX_ROWS_PER_FILE", "1000000"))


# ─── Pilot profiles (optional; only names and defaults) ────────────────────

def load_profiles() -> dict:
    path = Path(_env("SEASONAL_PILOTS_FILE", str(HERE / "config" / "seasonal_pilots.json")))
    if not path.exists():
        return {}
    with open(path) as fh:
        return {str(p["pilot_id"]): p for p in json.load(fh).get("pilots", [])}


def resolve_pilot(pilot_id) -> dict:
    raw = str(pilot_id or "").strip()
    if not raw.isdigit() or not (4 <= len(raw) <= 7):
        raise ValidationError("Enter the pilot ID as a number, for example 10106.")
    p = load_profiles().get(raw)
    if p:
        return {**p, "pilot_id": int(raw)}
    return {"pilot_id": int(raw), "name": f"Pilot {raw}"}


# ─── Pure helpers ───────────────────────────────────────────────────────────

def to_epoch_ist(send_date: str, send_time: str) -> int:
    """'2026-10-26', '22:30' (IST) -> 1793034000."""
    try:
        d, t = date.fromisoformat(send_date), dtime.fromisoformat(send_time)
    except Exception:
        raise ValidationError("Enter the send date and time.")
    return int(datetime.combine(d, t, tzinfo=IST).timestamp())


def describe_epoch(epoch: int) -> dict:
    ist = datetime.fromtimestamp(epoch, IST)
    utc = datetime.fromtimestamp(epoch, timezone.utc)
    us_east = datetime.fromtimestamp(epoch, ZoneInfo("America/New_York"))
    return {
        "epoch": epoch,
        "ist": ist.strftime("%d %b %Y, %H:%M IST"),
        "utc": utc.strftime("%d %b %Y, %H:%M UTC"),
        "us_east": us_east.strftime("%d %b %Y, %H:%M ") + us_east.tzname(),
    }


def today_folder(now: Optional[datetime] = None) -> str:
    """FOLDER = the day the run is created in OpsHub, in IST (YYYYMMDD),
    matching prod-one-time-scripts/<date>/ for the day the PR is raised."""
    return (now or datetime.now(timezone.utc)).astimezone(IST).strftime("%Y%m%d")


def validate_ticket(ticket: str) -> str:
    ticket = (ticket or "").strip().upper()
    if not TICKET_RE.match(ticket):
        raise ValidationError("Enter the ticket as PROJECT-NUMBER, for example EEOPS-70.")
    return ticket


def parse_uuid_list(raw: bytes) -> dict:
    """One UUID per line (a 'uuid' header line is tolerated and dropped)."""
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    seen, uuids, invalid, dupes = set(), [], [], 0
    for i, r in enumerate(rows):
        v = (r[0] if r else "").strip()
        if not v or (i == 0 and v.lower() == "uuid"):
            continue
        if not UUID_RE.match(v):
            invalid.append(v)
            continue
        if v in seen:
            dupes += 1
            continue
        seen.add(v)
        uuids.append(v)
    if not uuids:
        raise ValidationError("No valid UUIDs in the file. Put one UUID per line.")
    return {"uuids": uuids, "duplicates": dupes, "invalid_count": len(invalid), "invalid_sample": invalid[:5]}


def split_parts(uuids: list, max_rows: int = None) -> list:
    max_rows = max_rows or MAX_ROWS_PER_FILE()
    return [uuids[i:i + max_rows] for i in range(0, len(uuids), max_rows)] or [[]]


def render_csv(uuids: list) -> str:
    return "\n".join(uuids) + "\n"          # UUIDs only, no header


def file_names(pilot_id: str, event_type: str, n_parts: int, existing: set) -> tuple:
    """Named from the pilot ID: ('10106_winter.sh', ['10106_winter.csv']), adding
    _2, _3 ... when the date folder already has a run with that name."""
    label = str(pilot_id)
    label = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_") or "pilot"
    base = f"{label}_{SEASON.get(event_type, event_type.lower())}"
    existing_l = {e.lower() for e in existing}
    n = 1
    while True:
        stem = base if n == 1 else f"{base}_{n}"
        csvs = ([f"{stem.lower()}.csv"] if n_parts == 1 else
                [f"{stem.lower()}_part{i}.csv" for i in range(1, n_parts + 1)])
        if f"{stem}.sh".lower() not in existing_l and not any(c in existing_l for c in csvs):
            return f"{stem}.sh", csvs
        n += 1


def build_script(*, run_id: str, script_env: str, run_as: str, pilot: dict, event_type: str,
                 epoch: int, skip_subscription_check: bool, csv_files: list, ticket: str,
                 created_by: str, user_count: int) -> str:
    """Same command as the hand-written script. POSIX sh, so it works whether
    Jenkins runs it with sh or bash. Adds a log per CSV part and fails the build
    if the tool exits with an error in its first 30 seconds."""
    when = describe_epoch(epoch)
    L = [
        "#!/bin/bash",
        "# Generated by OpsHub (Seasonal Email tab). Create a new run instead of editing.",
        f"# Run:     {run_id}",
        f"# Pilot:   {pilot['name']} ({pilot['pilot_id']})",
        f"# Event:   {event_type}",
        f"# Send at: {when['ist']} / {when['utc']} / epoch {epoch}",
        f"# Users:   {user_count:,} in {len(csv_files)} file(s)",
        f"# Ticket:  {ticket}",
        f"# By:      {created_by}",
        "",
        f"ENV={script_env}",
        f'USER="{run_as}"',
        'DIR=$(cd "$(dirname "$0")" && pwd)',
        f"TOOL={DEVTOOL_SCRIPT}",
        "",
        'case "$ENV" in',
        "  prod-na|prod-na-2|prod-ca|prod-eu) ;;",
        '  *) echo "Please specify the correct environment. Exiting ..."; exit 1 ;;',
        "esac",
        '[ -x "$TOOL" ] || { echo "Seasonal email tool not found at $TOOL"; exit 1; }',
        "",
    ]
    for i, f in enumerate(csv_files, 1):
        log_name = f.rsplit(".", 1)[0] + ".log"
        L += [
            f'[ -s "$DIR/{f}" ] || {{ echo "User file {f} is missing or empty"; exit 1; }}',
            'sudo -u "$USER" nohup "$TOOL" run'
            f" -scheduledTime {epoch}"
            f" -eventType {event_type}"
            f" -skipUserSubscriptionsCheck {'true' if skip_subscription_check else 'false'}"
            f" -emailProcessorName {EMAIL_PROCESSOR}"
            f' -filePath "$DIR/{f}" > "$DIR/{log_name}" 2>&1 &',
            f"PID{i}=$!",
            f'echo "Started {f} as pid $PID{i}"',
            "",
        ]
    L += ["# Give the tool time to fail fast on bad input, then report.", "sleep 30", "STATUS=0"]
    for i, f in enumerate(csv_files, 1):
        log_name = f.rsplit(".", 1)[0] + ".log"
        L += [
            f'echo "----- {log_name} (last 40 lines) -----"',
            f'tail -n 40 "$DIR/{log_name}" || true',
            f'if kill -0 "$PID{i}" 2>/dev/null; then',
            f'  echo "{f}: still running (pid $PID{i})."',
            "else",
            f'  wait "$PID{i}"; RC=$?',
            f'  echo "{f}: exited with code $RC."',
            '  [ "$RC" -eq 0 ] || STATUS=1',
            "fi",
        ]
    L += ["exit $STATUS", ""]
    return "\n".join(L)


# ─── Run records ────────────────────────────────────────────────────────────

# PR_OPEN (validated automatically) -> READY (merged) -> QUEUED -> RUNNING -> SUCCESS | FAILED
# Manual Jenkins: READY -> MANUAL -> SUCCESS | FAILED (marked on the tab)
# Merge needs a passing validation of the PR's current files; trigger re-validates
# the files on master (what Jenkins runs) and is refused if that fails.
POLLED_STATES = {"PR_OPEN", "QUEUED", "RUNNING"}


@dataclass
class Run:
    run_id: str
    created_at: str
    created_by: str
    env: str
    pilot_id: str
    pilot_name: str
    event_type: str
    send_date: str
    send_time: str
    epoch: int
    ticket: str
    user_source: str
    filters: dict
    skip_subscription_check: bool
    user_count: int
    folder: str
    script_name: str
    csv_files: list
    state: str = "PR_OPEN"
    pr_number: Optional[int] = None
    pr_url: Optional[str] = None
    files_zip: Optional[str] = None
    target_ip: Optional[str] = None
    target_tag: Optional[str] = None
    jenkins_job: Optional[str] = None
    jenkins_queue_url: Optional[str] = None
    jenkins_build_number: Optional[int] = None
    jenkins_build_url: Optional[str] = None
    manual_params: Optional[dict] = None
    logged_to_history: bool = False
    triggered_by: Optional[str] = None
    triggered_at: Optional[str] = None
    finished_at: Optional[str] = None
    error: Optional[str] = None
    history: list = field(default_factory=list)
    # Validation of the files in the PR (before merge) and on master (before trigger):
    # {"ok", "at", "by", "source", "ref", "checks": [{"name", "status", "detail"}]}
    validation: Optional[dict] = None
    merged_by: Optional[str] = None
    merged_at: Optional[str] = None
    merge_sha: Optional[str] = None
    auto_merge_tried_ref: Optional[str] = None

    def note(self, msg: str):
        self.history.append({"at": _now(), "msg": msg})


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RunStore:
    """JSON per run in S3 (default bucket shared with OpsHub's audit logs), or a
    local folder when SEASONAL_LOCAL_STORE is set (local testing)."""

    def __init__(self):
        self.local = _env("SEASONAL_LOCAL_STORE")
        self.bucket = _env("SEASONAL_S3_BUCKET", "bidgely-support-ps")
        self.prefix = _env("SEASONAL_S3_PREFIX", "opshub/seasonal-email/runs/")
        self._lock = threading.Lock()
        if self.local:
            Path(self.local).mkdir(parents=True, exist_ok=True)

    def _s3(self):
        import boto3
        return boto3.client("s3")

    def _put(self, name: str, data: bytes, ctype: str):
        if self.local:
            (Path(self.local) / name).write_bytes(data)
        else:
            self._s3().put_object(Bucket=self.bucket, Key=self.prefix + name, Body=data,
                                  ContentType=ctype, ServerSideEncryption="AES256")

    def _get(self, name: str) -> bytes:
        if not re.match(r"^[A-Za-z0-9._-]+$", name):
            raise ValidationError("Invalid name.")
        if self.local:
            p = Path(self.local) / name
            if not p.exists():
                raise ValidationError("Not found.")
            return p.read_bytes()
        try:
            return self._s3().get_object(Bucket=self.bucket, Key=self.prefix + name)["Body"].read()
        except Exception as e:
            raise IntegrationError(f"Could not read {name} from S3: {e}")

    def save(self, run: Run):
        with self._lock:
            self._put(f"{run.run_id}.json", json.dumps(asdict(run), indent=2).encode(), "application/json")

    def get(self, run_id: str) -> Run:
        return Run(**json.loads(self._get(f"{run_id}.json")))

    def save_blob(self, name: str, data: bytes):
        self._put(name, data, "application/zip")

    def get_blob(self, name: str) -> bytes:
        return self._get(name)

    def list(self, limit: int = 100) -> list:
        runs = []
        try:
            if self.local:
                for p in Path(self.local).glob("*.json"):
                    runs.append(Run(**json.loads(p.read_text())))
            else:
                s3 = self._s3()
                for page in s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.prefix):
                    for o in page.get("Contents", []):
                        if o["Key"].endswith(".json"):
                            runs.append(Run(**json.loads(s3.get_object(Bucket=self.bucket, Key=o["Key"])["Body"].read())))
        except Exception as e:
            raise IntegrationError(f"Could not load seasonal email runs: {e}")
        runs.sort(key=lambda r: r.created_at, reverse=True)
        return runs[:limit]


store = RunStore()


# ─── Integrations ───────────────────────────────────────────────────────────

class StarburstClient:
    """Enabled users for a pilot — the same query PS runs by hand. Verified
    24 Nov 2026: identical UUIDs to gold.user_master for 10106 and 10127.

    Connects through starburst_ids.py, exactly like HER Revocation's Starburst
    lookup: same clusters/catalogs per NA2/NA/CA/EU, and the same logins —
      1. a personal Starburst login typed on the tab (used for this query only,
         never stored or logged), else
      2. the shared service account: DB_NA_* / DB_CA_* / DB_EU_* or
         STARBURST_USER / STARBURST_PASSWORD.
    """

    def __init__(self, env_code: str, user: Optional[str] = None, password: Optional[str] = None):
        self.cfg = env_cfg(env_code)
        self.user = (user or "").strip() or None
        self.password = password or None
        if bool(self.user) != bool(self.password):
            raise ValidationError("Enter both your Starburst login and password, or leave both blank "
                                  "to use OpsHub's shared Starburst account.")

    def catalog(self) -> str:
        try:
            import starburst_ids
            return starburst_ids._env_settings(self.cfg["code"])["catalog"]
        except ImportError:
            return self.cfg["catalog"]

    @staticmethod
    def build_query(catalog: str, pilot_id: int, filters: dict, count_only: bool) -> str:
        # pilot_id is validated as digits and user_meta_data.pilot_id is an integer,
        # so it's inlined as an int literal (same approach as starburst_ids.py).
        if not re.match(r"^[a-z_0-9]+$", catalog):
            raise ValidationError("Invalid catalog in configuration.")
        where = [f"pilot_id = {int(pilot_id)}", "user_status = 'ENABLED'"]
        if filters.get("exclude_no_email"):
            where.append("is_emailid_empty = false")
        if filters.get("exclude_notifications_disabled"):
            where.append("coalesce(notification_user_type, '') <> 'DISABLED'")
        if filters.get("exclude_test_users"):
            where.append("coalesce(is_test_user, false) = false")
        sel = "count(DISTINCT uuid)" if count_only else "DISTINCT uuid"
        return f"SELECT {sel} FROM {catalog}.public.user_meta_data WHERE " + " AND ".join(where)

    def _cursor(self):
        try:
            import starburst_ids
        except ImportError:
            raise IntegrationError("starburst_ids.py (HER Revocation's Starburst module) isn't next to seasonal_email.py.")
        try:
            conn = starburst_ids._connect(self.cfg["code"], self.user, self.password)
        except Exception as e:
            msg = str(e)
            if not self.user and not starburst_ids.get_status().get(self.cfg["code"], {}).get("configured"):
                raise ValidationError("No Starburst login: enter your own Starburst login on the tab, or set "
                                      "STARBURST_USER / STARBURST_PASSWORD (same as HER Revocation).")
            raise IntegrationError(f"Couldn’t connect to Starburst ({self.cfg['code']}): {msg}")
        return conn.cursor()

    def _run(self, sql: str):
        cur = self._cursor()
        cur.execute(sql)
        return cur

    def count(self, pilot_id: int, filters: dict) -> int:
        if _flag("SEASONAL_DRY_RUN"):
            return 1200
        try:
            return int(self._run(self.build_query(self.catalog(), pilot_id, filters, True)).fetchone()[0])
        except (ValidationError, IntegrationError):
            raise
        except Exception as e:
            raise IntegrationError(f"Starburst count failed: {e}")

    def fetch(self, pilot_id: int, filters: dict) -> list:
        if _flag("SEASONAL_DRY_RUN"):
            return [str(uuidlib.UUID(int=i + 1)) for i in range(1200)]
        try:
            cur = self._run(self.build_query(self.catalog(), pilot_id, filters, False))
            out = []
            while True:
                rows = cur.fetchmany(50000)
                if not rows:
                    return out
                out.extend(r[0] for r in rows)
        except (ValidationError, IntegrationError):
            raise
        except Exception as e:
            raise IntegrationError(f"Starburst user list failed: {e}")

    def statuses(self, pilot_id: int, uuids: list) -> dict:
        """{uuid: user_status} for the given UUIDs that belong to this pilot.
        A UUID missing from the result isn't a user of this pilot at all."""
        uuids = [u for u in uuids if UUID_RE.match(u)]       # validated, so safe to inline
        if not uuids:
            return {}
        if _flag("SEASONAL_DRY_RUN"):
            return {u: "ENABLED" for u in uuids}
        sql = (f"SELECT lower(CAST(uuid AS VARCHAR)), user_status FROM {self.catalog()}.public.user_meta_data "
               f"WHERE pilot_id = {int(pilot_id)} AND lower(CAST(uuid AS VARCHAR)) IN ("
               + ", ".join(f"'{u.lower()}'" for u in uuids) + ")")
        try:
            out = {}
            for u, st in self._run(sql).fetchall():
                # a user can have several rows; ENABLED wins
                if out.get(str(u).lower()) != "ENABLED":
                    out[str(u).lower()] = st
            return out
        except (ValidationError, IntegrationError):
            raise
        except Exception as e:
            raise IntegrationError(f"Starburst user check failed: {e}")


class GitHubClient:
    """Branch + PR on bidgely/Utils, validation reads, PR comments and the merge.

    SEASONAL_GITHUB_TOKEN       creates the branch, the PR and the comments.
    SEASONAL_GITHUB_MERGE_TOKEN optional: the user allowed to merge to master
                                (falls back to SEASONAL_GITHUB_TOKEN).
    In dry run the "repo" is a local folder and each PR is a small JSON file in
    <dry dir>/.prs/, so the whole validate -> merge -> trigger chain can be tried
    locally (edit a generated file there to see validation catch it)."""
    API = "https://api.github.com"

    def __init__(self):
        self.repo = _env("SEASONAL_GITHUB_REPO", "bidgely/Utils")
        self.base = _env("SEASONAL_GITHUB_BASE", "master")
        self.token = _env("SEASONAL_GITHUB_TOKEN")
        self.merge_token = _env("SEASONAL_GITHUB_MERGE_TOKEN") or self.token
        self.merge_method = _env("SEASONAL_MERGE_METHOD", "squash")
        self.dry = _flag("SEASONAL_DRY_RUN")
        self.dry_dir = Path(_env("SEASONAL_DRY_RUN_DIR", "/tmp/opshub_seasonal_dryrun"))

    def _call(self, method, path, ok404=False, token=None, **kw):
        token = token or self.token
        if not token:
            raise IntegrationError("GitHub token is not configured (SEASONAL_GITHUB_TOKEN).")
        r = requests.request(method, f"{self.API}/repos/{self.repo}{path}", timeout=120,
                             headers={"Authorization": f"Bearer {token}",
                                      "Accept": "application/vnd.github+json"}, **kw)
        if ok404 and r.status_code == 404:
            return None
        if r.status_code >= 300:
            msg = r.text[:300]
            try:
                msg = r.json().get("message", msg)
            except Exception:
                pass
            raise IntegrationError(f"GitHub {method} {path.split('?')[0]} failed ({r.status_code}): {msg}")
        return r.json() if r.content else {}

    # ── dry-run PR records ──
    def _dry_pr_path(self, number: int) -> Path:
        return self.dry_dir / ".prs" / f"{int(number)}.json"

    def _dry_pr(self, number: int) -> dict:
        p = self._dry_pr_path(number)
        if not p.exists():
            raise IntegrationError(f"PR #{number} not found (dry run).")
        return json.loads(p.read_text())

    def _dry_save(self, number: int, pr: dict):
        self._dry_pr_path(number).write_text(json.dumps(pr, indent=2))

    def _dry_head(self, pr: dict) -> str:
        h = hashlib.sha1()
        for path in sorted(pr["files"]):
            f = self.dry_dir / path
            h.update(path.encode() + b"\0" + (f.read_bytes() if f.exists() else b"<missing>") + b"\0")
        return h.hexdigest()

    def existing_files(self, folder: str) -> set:
        """Names already in prod-one-time-scripts/<folder>/ on the base branch."""
        if self.dry:
            d = self.dry_dir / SCRIPTS_DIR() / folder
            return {p.name for p in d.iterdir()} if d.exists() else set()
        if not self.token:
            return set()
        items = self._call("GET", f"/contents/{SCRIPTS_DIR()}/{folder}?ref={self.base}", ok404=True) or []
        return {i["name"] for i in items if isinstance(i, dict)}

    def open_pr(self, folder: str, files: dict, title: str, body: str, branch: str) -> tuple:
        """Creates <branch> from master with the files, and a PR from it to master.
        files: {name: (content, executable)} -> (pr_number, pr_url)."""
        if self.dry:
            d = self.dry_dir / SCRIPTS_DIR() / folder
            d.mkdir(parents=True, exist_ok=True)
            for name, (content, exe) in files.items():
                (d / name).write_text(content)
                if exe:
                    (d / name).chmod(0o755)
            (self.dry_dir / ".prs").mkdir(parents=True, exist_ok=True)
            number = len(list((self.dry_dir / ".prs").glob("*.json"))) + 1
            self._dry_save(number, {"branch": branch, "title": title, "merged": False, "closed": False,
                                    "files": [f"{SCRIPTS_DIR()}/{folder}/{n}" for n in files],
                                    "comments": []})
            return number, f"file://{d}"
        base_sha = self._call("GET", f"/git/ref/heads/{self.base}")["object"]["sha"]
        base_tree = self._call("GET", f"/git/commits/{base_sha}")["tree"]["sha"]
        tree = []
        for name, (content, exe) in files.items():
            blob = self._call("POST", "/git/blobs", json={
                "content": base64.b64encode(content.encode()).decode(), "encoding": "base64"})
            tree.append({"path": f"{SCRIPTS_DIR()}/{folder}/{name}", "mode": "100755" if exe else "100644",
                         "type": "blob", "sha": blob["sha"]})
        new_tree = self._call("POST", "/git/trees", json={"base_tree": base_tree, "tree": tree})["sha"]
        commit = self._call("POST", "/git/commits", json={"message": title, "tree": new_tree,
                                                          "parents": [base_sha]})["sha"]
        self._call("POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit})
        pr = self._call("POST", "/pulls", json={"title": title, "head": branch, "base": self.base, "body": body})
        return pr["number"], pr["html_url"]

    def pr_info(self, number: int) -> dict:
        if self.dry:
            pr = self._dry_pr(number)
            return {"state": "closed" if (pr["merged"] or pr["closed"]) else "open", "merged": pr["merged"],
                    "head_sha": self._dry_head(pr), "base": self.base, "mergeable": True,
                    "merge_commit_sha": pr.get("merge_sha")}
        pr = self._call("GET", f"/pulls/{number}")
        return {"state": pr.get("state"), "merged": bool(pr.get("merged")), "head_sha": pr["head"]["sha"],
                "base": pr["base"]["ref"], "mergeable": pr.get("mergeable"),
                "merge_commit_sha": pr.get("merge_commit_sha")}

    def pr_state(self, number: int) -> str:
        info = self.pr_info(number)
        return "merged" if info["merged"] else info["state"]

    def pr_files(self, number: int) -> list:
        """[{path, status, sha}] for every file the PR changes."""
        if self.dry:
            return [{"path": p, "status": "added" if (self.dry_dir / p).exists() else "removed", "sha": p}
                    for p in self._dry_pr(number)["files"]]
        out, page = [], 1
        while True:
            items = self._call("GET", f"/pulls/{number}/files?per_page=100&page={page}")
            out += [{"path": i["filename"], "status": i["status"], "sha": i.get("sha")} for i in items]
            if len(items) < 100:
                return out
            page += 1

    def folder_files(self, folder: str, ref: Optional[str] = None) -> dict:
        """{name: blob sha} in prod-one-time-scripts/<folder>/ on <ref> (default master)."""
        if self.dry:
            d = self.dry_dir / SCRIPTS_DIR() / folder
            return {p.name: f"{SCRIPTS_DIR()}/{folder}/{p.name}" for p in d.iterdir()} if d.exists() else {}
        items = self._call("GET", f"/contents/{SCRIPTS_DIR()}/{folder}?ref={ref or self.base}", ok404=True) or []
        return {i["name"]: i["sha"] for i in items if isinstance(i, dict) and i.get("type") == "file"}

    def read_blob(self, sha: str) -> bytes:
        if self.dry:
            return (self.dry_dir / sha).read_bytes()
        b = self._call("GET", f"/git/blobs/{sha}")
        return base64.b64decode(b["content"]) if b.get("encoding") == "base64" else b["content"].encode()

    def comment(self, number: int, text: str):
        """PR comment; failures are logged, never fatal."""
        try:
            if self.dry:
                pr = self._dry_pr(number)
                pr["comments"].append(text)
                self._dry_save(number, pr)
                return
            self._call("POST", f"/issues/{number}/comments", json={"body": text})
        except Exception as e:
            log.warning("PR #%s comment failed: %s", number, e)

    def merge(self, number: int, head_sha: str, title: str) -> str:
        """Merges only if the PR head is still head_sha (what was validated).
        Returns the merge commit sha."""
        if self.dry:
            pr = self._dry_pr(number)
            if self._dry_head(pr) != head_sha:
                raise IntegrationError("The PR changed after it was validated. Validate again.")
            pr.update(merged=True, merge_sha="dry" + head_sha[:12])
            self._dry_save(number, pr)
            return pr["merge_sha"]
        if not self.merge_token:
            raise IntegrationError("No GitHub user is set up to merge (SEASONAL_GITHUB_MERGE_TOKEN).")
        try:
            r = self._call("PUT", f"/pulls/{number}/merge", token=self.merge_token,
                           json={"sha": head_sha, "merge_method": self.merge_method, "commit_title": title})
        except IntegrationError as e:
            msg = str(e)
            if "(409)" in msg:
                raise IntegrationError("The PR changed after it was validated. Validate again.")
            if "(405)" in msg or "(403)" in msg:
                raise IntegrationError(f"GitHub didn’t allow the merge: {msg}. The merge user needs "
                                       f"permission to merge to {self.base} (branch protection).")
            raise
        return r.get("sha", "")


# server.py sets this to add finished runs to OpsHub's shared Run History tab.
RUN_HISTORY_WRITER: Optional[Callable[[dict], None]] = None

# server.py sets this to use _get_cross_account_client and <ENV>_DESTINATION_ROLE_ARN.
EC2_CLIENT_FACTORY: Optional[Callable[[str, str], object]] = None   # (env_code, region) -> ec2 client


class DevToolsLocator:
    """Live DevTools server for an environment. Servers rotate weekly, so the IP
    is read from the EC2 Name tag at trigger time."""

    def __init__(self, env_code: str):
        self.cfg = env_cfg(env_code)
        self.verified = True

    def _ec2(self):
        if EC2_CLIENT_FACTORY:
            return EC2_CLIENT_FACTORY(self.cfg["code"], self.cfg["aws_region"])
        import boto3
        return boto3.client("ec2", region_name=self.cfg["aws_region"])

    def live_ips(self) -> list:
        if _flag("SEASONAL_DRY_RUN"):
            return ["127.0.0.1"]
        try:
            resp = self._ec2().describe_instances(Filters=[
                {"Name": "tag:Name", "Values": [self.cfg["devtools_tag"]]},
                {"Name": "instance-state-name", "Values": ["running"]}])
        except Exception as e:
            raise IntegrationError(f"Couldn’t look up the DevTools server in {self.cfg['code']}: {e}")
        return sorted({i["PrivateIpAddress"] for r in resp["Reservations"] for i in r["Instances"]
                       if i.get("PrivateIpAddress")})

    def resolve(self, override: Optional[str] = None) -> str:
        override = (override or "").strip() or None
        if override and not IPV4_RE.match(override):
            raise ValidationError("Enter the IP as a plain address, for example 10.2.3.6.")
        try:
            ips = self.live_ips()
        except IntegrationError as e:
            if override:
                self.verified = False
                return override
            raise ValidationError(f"{e} Enter the DevTools IP in the IP box.")
        tag = self.cfg["devtools_tag"]
        if override:
            if override not in ips:
                raise ValidationError(f"{override} isn’t a running {tag} server in {self.cfg['code']}. "
                                      f"Live: {', '.join(ips) or 'none'}.")
            return override
        if len(ips) == 1:
            return ips[0]
        if not ips:
            raise ValidationError(f"No running {tag} server in {self.cfg['code']}. A deployment may be in progress.")
        raise ValidationError(f"More than one live {tag} server ({', '.join(ips)}). Enter the one to use.")


class JenkinsClient:
    def __init__(self):
        self.base = _env("SEASONAL_JENKINS_URL", "http://jenkins.bidgely.com").rstrip("/")
        self.auth = (_env("SEASONAL_JENKINS_USER", ""), _env("SEASONAL_JENKINS_TOKEN", ""))

    def job_url(self, job: str) -> str:
        return f"{self.base}/job/{job}/"

    def trigger(self, job: str, params: dict) -> str:
        try:
            r = requests.post(f"{self.base}/job/{job}/buildWithParameters", data=params, auth=self.auth,
                              timeout=60, allow_redirects=False)
        except requests.RequestException as e:
            raise IntegrationError(f"Couldn’t reach Jenkins: {e}")
        if r.status_code not in (200, 201):
            raise IntegrationError(f"Jenkins rejected the build ({r.status_code}): {r.text[:300]}")
        loc = r.headers.get("Location")
        if not loc:
            raise IntegrationError("Jenkins accepted the build but returned no queue location.")
        return loc if loc.endswith("/") else loc + "/"

    def queue_status(self, queue_url: str) -> dict:
        r = requests.get(f"{queue_url}api/json", auth=self.auth, timeout=30)
        r.raise_for_status()
        return r.json()

    def build_status(self, build_url: str) -> dict:
        r = requests.get(f"{build_url.rstrip('/')}/api/json?tree=building,result,number,url", auth=self.auth, timeout=30)
        r.raise_for_status()
        return r.json()

    def console(self, build_url: str) -> str:
        r = requests.get(f"{build_url.rstrip('/')}/consoleText", auth=self.auth, timeout=30)
        r.raise_for_status()
        text = r.text
        for secret in filter(None, [self.auth[1]] + [env_cfg(c)["api_token"] for c in ENVIRONMENTS]):
            text = text.replace(secret, "****")
        return text[-20000:]


class JiraClient:
    def __init__(self):
        self.base = _env("SEASONAL_JIRA_URL", "https://bidgely.atlassian.net").rstrip("/")
        self.auth = (_env("SEASONAL_JIRA_EMAIL", ""), _env("SEASONAL_JIRA_TOKEN", ""))
        self.dry = _flag("SEASONAL_DRY_RUN")

    def check(self, key: str, pilot: dict) -> dict:
        if not modes()["jira"]:
            return {"summary": "", "status": "not checked",
                    "warnings": ["Jira isn’t connected yet, so the ticket wasn’t checked and won’t be updated."]}
        if self.dry:
            return {"summary": f"{pilot['name']} seasonal email (dry run)", "status": "Open", "warnings": []}
        try:
            r = requests.get(f"{self.base}/rest/api/2/issue/{key}?fields=summary,status", auth=self.auth, timeout=30)
        except requests.RequestException as e:
            raise IntegrationError(f"Couldn’t reach Jira: {e}")
        if r.status_code == 404:
            raise ValidationError(f"Ticket {key} doesn’t exist, or OpsHub can’t see it.")
        if r.status_code >= 300:
            raise IntegrationError(f"Jira lookup failed ({r.status_code}).")
        f = r.json()["fields"]
        summary, status = f.get("summary", ""), f["status"]["name"]
        warnings = []
        if f["status"].get("statusCategory", {}).get("key") == "done":
            warnings.append(f"{key} is already {status}. Updates will still be posted to it.")
        names = [pilot["name"], str(pilot["pilot_id"])] + pilot.get("aliases", [])
        if not any(n and n.lower() in summary.lower() for n in names):
            warnings.append(f"{key} (“{summary}”) doesn’t mention {pilot['name']}. Check it’s the right ticket.")
        return {"summary": summary, "status": status, "warnings": warnings}

    def comment(self, key: str, text: str):
        if not modes()["jira"]:
            return
        if self.dry:
            log.info("[dry-run] Jira comment on %s:\n%s", key, text)
            return
        try:
            r = requests.post(f"{self.base}/rest/api/2/issue/{key}/comment", json={"body": text},
                              auth=self.auth, timeout=30)
            if r.status_code >= 300:
                log.warning("Jira comment on %s failed (%s)", key, r.status_code)
        except requests.RequestException as e:
            log.warning("Jira comment on %s failed: %s", key, e)


# ─── Flow ───────────────────────────────────────────────────────────────────

def _yes(v) -> bool:
    return str(v or "").lower() in ("1", "true", "on", "yes")


def validate_request(form: dict, now_epoch: Optional[int] = None) -> dict:
    pilot = resolve_pilot(form.get("pilot_id"))
    cfg = env_cfg(form.get("env"))
    event_type = form.get("event_type", "")
    if event_type not in EVENT_TYPES:
        raise ValidationError("Choose the season.")
    epoch = to_epoch_ist(form.get("send_date", ""), form.get("send_time", ""))
    lead = int(_env("SEASONAL_MIN_LEAD_MINUTES", "30")) * 60
    if epoch < (now_epoch or int(time.time())) + lead:
        raise ValidationError(f"Pick a send time at least {lead // 60} minutes from now, "
                              "so there’s time to review and merge the PR.")
    source = form.get("user_source", "starburst")
    if source not in ("starburst", "upload"):
        raise ValidationError("Choose where the user list comes from.")
    skip = _yes(form.get("skip_subscription_check"))
    if skip and not _yes(form.get("skip_ack")):
        raise ValidationError("Confirm that skipping the subscription check is intended.")
    filters = {k: _yes(form.get(k)) for k in ("exclude_no_email", "exclude_notifications_disabled", "exclude_test_users")}
    return {"pilot": pilot, "cfg": cfg, "env": cfg["code"], "event_type": event_type, "epoch": epoch,
            "send_date": form["send_date"], "send_time": form["send_time"],
            "ticket": validate_ticket(form.get("ticket", "")),
            "user_source": source, "filters": filters, "skip": skip}


def count_users(form: dict) -> dict:
    """Live count for the User List card: needs only pilot ID, environment and
    filters (no ticket/date), so the tab can show it as soon as those are set."""
    pilot = resolve_pilot(form.get("pilot_id"))
    cfg = env_cfg(form.get("env"))
    filters = {k: _yes(form.get(k)) for k in ("exclude_no_email", "exclude_notifications_disabled", "exclude_test_users")}
    sb = StarburstClient(cfg["code"], form.get("sb_user"), form.get("sb_password"))
    count = sb.count(pilot["pilot_id"], filters)
    enabled = sb.count(pilot["pilot_id"], {}) if any(filters.values()) else count
    return {"pilot_name": pilot["name"], "env": cfg["code"], "catalog": sb.catalog(),
            "user_count": count, "enabled_count": enabled}


def preview(form: dict, upload: Optional[bytes]) -> dict:
    v = validate_request(form)
    when = describe_epoch(v["epoch"])
    out = {"when": when, "env": v["env"], "script_env": v["cfg"]["script_env"],
           "jenkins_job": v["cfg"]["jenkins_job"], "pilot_name": v["pilot"]["name"]}
    if v["user_source"] == "upload":
        if not upload:
            raise ValidationError("Choose the file with the user list.")
        stats = parse_uuid_list(upload)
        out.update(user_count=len(stats["uuids"]), duplicates=stats["duplicates"],
                   invalid_count=stats["invalid_count"], invalid_sample=stats["invalid_sample"])
    else:
        sb = StarburstClient(v["env"], form.get("sb_user"), form.get("sb_password"))
        out["user_count"] = sb.count(v["pilot"]["pilot_id"], v["filters"])
        out["enabled_count"] = sb.count(v["pilot"]["pilot_id"], {})
    parts = max(1, -(-out["user_count"] // MAX_ROWS_PER_FILE()))
    folder = today_folder()
    existing = GitHubClient().existing_files(folder)
    script, csvs = file_names(str(v["pilot"]["pilot_id"]), v["event_type"], parts, existing)
    out.update(parts=parts, folder=folder, script_name=script, csv_files=csvs,
               path=f"{SCRIPTS_DIR()}/{folder}/",
               ticket=JiraClient().check(v["ticket"], v["pilot"]))
    return out


def create_run(form: dict, upload: Optional[bytes], user: str) -> Run:
    v = validate_request(form)
    pilot, cfg = v["pilot"], v["cfg"]
    JiraClient().check(v["ticket"], pilot)

    if v["user_source"] == "upload":
        if not upload:
            raise ValidationError("Choose the file with the user list.")
        uuids = parse_uuid_list(upload)["uuids"]
    else:
        uuids = StarburstClient(v["env"], form.get("sb_user"), form.get("sb_password")).fetch(pilot["pilot_id"], v["filters"])
        if not uuids:
            raise ValidationError("Starburst returned no users for this pilot and these filters.")

    parts = split_parts(uuids)
    when = describe_epoch(v["epoch"])
    folder = today_folder()
    gh = GitHubClient()
    script_name, csv_names = file_names(str(pilot["pilot_id"]), v["event_type"],
                                        len(parts), gh.existing_files(folder))
    run_id = f"{datetime.now(timezone.utc):%Y%m%d}-{uuidlib.uuid4().hex[:8]}"

    script = build_script(run_id=run_id, script_env=cfg["script_env"], run_as=cfg["run_as"], pilot=pilot,
                          event_type=v["event_type"], epoch=v["epoch"], skip_subscription_check=v["skip"],
                          csv_files=csv_names, ticket=v["ticket"], created_by=user, user_count=len(uuids))
    files = {script_name: (script, True)}
    for name, part in zip(csv_names, parts):
        files[name] = (render_csv(part), False)

    run = Run(run_id=run_id, created_at=_now(), created_by=user, env=v["env"],
              pilot_id=str(pilot["pilot_id"]), pilot_name=pilot["name"], event_type=v["event_type"],
              send_date=v["send_date"], send_time=v["send_time"], epoch=v["epoch"], ticket=v["ticket"],
              user_source=v["user_source"], filters=v["filters"], skip_subscription_check=v["skip"],
              user_count=len(uuids), folder=folder, script_name=script_name, csv_files=csv_names,
              jenkins_job=cfg["jenkins_job"])

    src = "Starburst" if v["user_source"] == "starburst" else "uploaded list"
    run.note(f"Run created by {user}: {len(uuids):,} users from {src}, {cfg['script_env']}, "
             f"send {when['ist']}, {SCRIPTS_DIR()}/{folder}/{script_name}, "
             f"skip subscription check {'on' if v['skip'] else 'off'}.")
    if not modes()["github"]:
        run.files_zip = f"{run_id}.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, (content, exe) in files.items():
                info = zipfile.ZipInfo(f"{SCRIPTS_DIR()}/{folder}/{name}")
                info.external_attr = (0o100755 if exe else 0o100644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, content)
        store.save_blob(run.files_zip, buf.getvalue())
        run.note(f"Files ready: add {SCRIPTS_DIR()}/{folder}/{script_name} and its CSV to Utils in a PR.")
        store.save(run)
        _validate_quietly(run, user, form)
        JiraClient().comment(v["ticket"], _ticket_text(run, "Seasonal email run created in OpsHub", []))
        return run

    title = f"{pilot['name']} {SEASON[v['event_type']]} seasonal email – {v['ticket']}"
    body = (f"Created from the OpsHub Seasonal Email tab by {user} (run `{run_id}`).\n\n"
            f"- Pilot: {pilot['name']} ({pilot['pilot_id']}), {cfg['script_env']}\n"
            f"- Event: {v['event_type']}\n- Send at: {when['ist']} (epoch {v['epoch']})\n"
            f"- Users: {len(uuids):,} from {v['user_source']} in {len(parts)} file(s)\n"
            f"- Skip subscription check: {v['skip']}\n- Ticket: {v['ticket']}\n"
            f"- Jenkins: {cfg['jenkins_job']} with FOLDER={folder}, SCRIPT={script_name}\n")
    try:
        run.pr_number, run.pr_url = gh.open_pr(folder, files, title, body,
                                               branch=f"opshub/seasonal-{folder}-{script_name[:-3].lower()}-{run_id[-8:]}")
    except IntegrationError as e:
        run.state, run.error = "ERROR", str(e)
        run.note(f"PR creation failed: {e}")
        _add_to_run_history(run)
        store.save(run)
        raise
    run.note(f"PR opened: {run.pr_url} (branch from {gh.base})")
    store.save(run)
    JiraClient().comment(v["ticket"], _ticket_text(run, "Seasonal email run created in OpsHub",
                                                    [f"PR: {run.pr_url} (validated by OpsHub before merge)"]))
    _validate_quietly(run, user, form)
    _auto_merge(run)
    return run


def _validate_quietly(run: Run, user: str, form: Optional[dict] = None):
    """Validation right after the files are created. A failure to *run* it (GitHub or
    Starburst unreachable) is noted, not raised: the run exists and can be re-validated."""
    form = form or {}
    try:
        validate_run(run, user, form.get("sb_user"), form.get("sb_password"))
    except (ValidationError, IntegrationError) as e:
        run.note(f"Validation couldn’t run: {e} Use Validate on the run to try again.")
        store.save(run)


# ─── Validation (before merge, and again before trigger) ───────────────────

VALIDATE_SAMPLE = lambda: int(_env("SEASONAL_VALIDATE_SAMPLE", "200"))
_CMD_RE = re.compile(r'"\$TOOL" run(?P<args>.*?)(?:>|$)', re.M)
_FLAG_RE = re.compile(r'-(\w+) ("[^"]*"|\S+)')


def _expected_script(run: Run) -> str:
    cfg = env_cfg(run.env)
    return build_script(run_id=run.run_id, script_env=cfg["script_env"], run_as=cfg["run_as"],
                        pilot={"name": run.pilot_name, "pilot_id": int(run.pilot_id)},
                        event_type=run.event_type, epoch=run.epoch,
                        skip_subscription_check=run.skip_subscription_check, csv_files=run.csv_files,
                        ticket=run.ticket, created_by=run.created_by, user_count=run.user_count)


def check_files(run: Run, files: dict, changed: Optional[list] = None, sb_user: Optional[str] = None,
                sb_password: Optional[str] = None, now_epoch: Optional[int] = None) -> list:
    """Checks the script and user list(s) for a run. files = {name: bytes}.
    changed = the PR's changed files ([{path, status}]) when checking a PR.
    Returns [{name, status: pass|warn|fail, detail}]; any fail blocks merge/trigger."""
    checks = []

    def add(name, status, detail):
        checks.append({"name": name, "status": status, "detail": detail})

    cfg = env_cfg(run.env)
    prefix = f"{SCRIPTS_DIR()}/{run.folder}/"
    expected = [run.script_name] + list(run.csv_files)

    # 1. The PR holds exactly this run's files, in today's folder, and nothing else.
    if changed is not None:
        want = {prefix + n for n in expected}
        got = {c["path"] for c in changed if c["status"] != "removed"}
        extra = sorted({c["path"] for c in changed} - want)
        removed = sorted(c["path"] for c in changed if c["status"] == "removed")
        missing = sorted(want - got)
        problems = ([f"unexpected: {', '.join(extra[:5])}"] if extra else []) + \
                   ([f"deleted: {', '.join(removed[:5])}"] if removed else []) + \
                   ([f"missing: {', '.join(missing)}"] if missing else [])
        add("Files in the PR", "fail" if problems else "pass",
            "; ".join(problems) if problems else f"Only {', '.join(expected)} in {prefix}")

    missing = [n for n in expected if n not in files]
    if missing:
        add("Files present", "fail", f"Not found: {', '.join(missing)}")

    # 2. The script.
    if run.script_name in files:
        text = files[run.script_name].decode("utf-8", errors="replace")
        exp = _expected_script(run)
        if text == exp:
            add("Script unchanged", "pass", "Same as OpsHub generated it (no hand edits).")
        else:
            a, b = text.splitlines(), exp.splitlines()
            n = next((i for i in range(max(len(a), len(b))) if (a[i:i + 1] or [None]) != (b[i:i + 1] or [None])), 0)
            add("Script unchanged", "fail",
                f"Differs from what OpsHub generated at line {n + 1}: "
                f"{(a[n] if n < len(a) else '<end of file>')[:120]!r}. Create a new run instead of editing the script.")

        def line_value(key):
            m = re.search(rf"^{key}=\"?([^\"\n]*)\"?$", text, re.M)
            return m.group(1).strip() if m else None

        env_v = line_value("ENV")
        add("Environment", "pass" if env_v == cfg["script_env"] else "fail",
            f"ENV={env_v} (expected {cfg['script_env']} for {run.env})")
        user_v = line_value("USER")
        add("Runs as", "pass" if user_v == cfg["run_as"] else "fail", f"USER={user_v} (expected {cfg['run_as']})")
        tool_v = line_value("TOOL")
        add("DevTools command", "pass" if tool_v == DEVTOOL_SCRIPT else "fail", f"TOOL={tool_v}")

        cmds = [dict((k, v.strip('"')) for k, v in _FLAG_RE.findall(m.group("args")))
                for m in _CMD_RE.finditer(text)]
        if not cmds:
            add("Seasonal email command", "fail", "No triggerSeasonalEmail command found in the script.")
        else:
            when = describe_epoch(run.epoch)
            times = {c.get("scheduledTime") for c in cmds}
            lead = int(_env("SEASONAL_MIN_LEAD_MINUTES", "30")) * 60
            now = now_epoch or int(time.time())
            if times != {str(run.epoch)}:
                add("Send time", "fail", f"-scheduledTime {', '.join(sorted(t or '?' for t in times))} "
                                         f"(expected {run.epoch} = {when['ist']})")
            elif run.epoch < now + lead:
                add("Send time", "fail", f"{when['ist']} is less than {lead // 60} minutes away or already passed. "
                                         "Create a new run with a later time.")
            elif run.epoch > now + 90 * 86400:
                add("Send time", "warn", f"{when['ist']} is more than 90 days away. Check the date.")
            else:
                add("Send time", "pass", f"{when['ist']} / {when['utc']} (epoch {run.epoch})")
            ev = {c.get("eventType") for c in cmds}
            add("Event type", "pass" if ev == {run.event_type} else "fail",
                f"-eventType {', '.join(sorted(e or '?' for e in ev))} (expected {run.event_type})")
            skip = {c.get("skipUserSubscriptionsCheck") for c in cmds}
            want_skip = "true" if run.skip_subscription_check else "false"
            add("Subscription check", "pass" if skip == {want_skip} else "fail",
                f"-skipUserSubscriptionsCheck {', '.join(sorted(x or '?' for x in skip))} (expected {want_skip})")
            proc = {c.get("emailProcessorName") for c in cmds}
            add("Email processor", "pass" if proc == {EMAIL_PROCESSOR} else "fail",
                f"-emailProcessorName {', '.join(sorted(x or '?' for x in proc))}")
            paths = [c.get("filePath", "") for c in cmds]
            names = [x.split("/")[-1] for x in paths]
            ok = sorted(names) == sorted(run.csv_files) and all(x.startswith("$DIR/") for x in paths)
            add("User files in script", "pass" if ok else "fail",
                f"Each user file once: {', '.join(names)}" if ok else
                f"Script uses {', '.join(names) or 'none'}; expected {', '.join(run.csv_files)} (each once).")

        if shutil.which("sh"):
            r = subprocess.run(["sh", "-n"], input=text, capture_output=True, text=True, timeout=30)
            add("Script syntax", "pass" if r.returncode == 0 else "fail",
                "sh -n OK" if r.returncode == 0 else r.stderr.strip()[:200])

    # 3. The user list(s).
    max_rows = MAX_ROWS_PER_FILE()
    seen, dupes, bad, total, big, sample_pool = set(), 0, [], 0, [], []
    for name in run.csv_files:
        if name not in files:
            continue
        lines = files[name].decode("utf-8", errors="replace").split("\n")
        if lines and lines[-1] == "":
            lines = lines[:-1]
        if len(lines) > max_rows:
            big.append(f"{name}: {len(lines):,} rows")
        for i, line in enumerate(lines, 1):
            v = line.strip()
            if not UUID_RE.match(v):
                if len(bad) < 3:
                    bad.append(f"{name} line {i}: {v[:40]!r}")
                elif len(bad) == 3:
                    bad.append("…")
                continue
            total += 1
            k = v.lower()
            if k in seen:
                dupes += 1
            else:
                seen.add(k)
                sample_pool.append(v)
    if any(n in files for n in run.csv_files):
        add("User list format", "fail" if bad else "pass",
            ("Not a UUID: " + "; ".join(bad)) if bad else "One UUID per line, no header, no blank lines.")
        add("No duplicate users", "fail" if dupes else "pass",
            f"{dupes:,} repeated UUID(s)" if dupes else f"{len(seen):,} unique users")
        add("User count", "pass" if total == run.user_count else "fail",
            f"{total:,} rows in the file(s); the run was created with {run.user_count:,}")
        add("Rows per file", "fail" if big else "pass",
            ("Over " + f"{max_rows:,}: " + ", ".join(big)) if big else f"Each file ≤ {max_rows:,} rows")

    # 4. Users really belong to this pilot (random sample, checked in Starburst).
    if sample_pool:
        sample = random.sample(sample_pool, min(VALIDATE_SAMPLE(), len(sample_pool)))
        try:
            sb = StarburstClient(run.env, sb_user, sb_password)
            st = sb.statuses(int(run.pilot_id), sample)
            not_in = [u for u in sample if u.lower() not in st]
            not_enabled = [u for u in sample if st.get(u.lower()) not in (None, "ENABLED")]
            if not_in:
                add("Users belong to the pilot", "fail",
                    f"{len(not_in)} of {len(sample)} sampled users are not users of pilot {run.pilot_id} "
                    f"in {run.env} (e.g. {not_in[0]}). Wrong list, pilot or environment?")
            elif not_enabled:
                add("Users belong to the pilot", "warn",
                    f"All {len(sample)} sampled users are in pilot {run.pilot_id}, but {len(not_enabled)} "
                    f"are no longer ENABLED.")
            else:
                add("Users belong to the pilot", "pass",
                    f"{len(sample)} random users checked in Starburst: all ENABLED in pilot {run.pilot_id}")
            if run.user_source == "starburst":
                now_count = sb.count(int(run.pilot_id), run.filters)
                diff = now_count - run.user_count
                add("User count still current", "pass" if diff == 0 else "warn",
                    f"Starburst now returns {now_count:,} ({diff:+,} since the run was created)")
        except (ValidationError, IntegrationError) as e:
            add("Users belong to the pilot", "fail" if run.user_source == "upload" else "warn",
                f"Couldn’t check in Starburst: {e}")

    # 5. Another live run for the same pilot and season (double send?).
    try:
        others = [o for o in store.list(limit=200) if o.run_id != run.run_id and o.pilot_id == run.pilot_id
                  and o.env == run.env and o.event_type == run.event_type
                  and o.state not in ("CANCELLED", "FAILED", "ERROR") and abs(o.epoch - run.epoch) < 14 * 86400]
    except IntegrationError:
        others = []
    add("Other runs for this pilot", "warn" if others else "pass",
        ("Also active: " + ", ".join(f"{o.run_id} ({o.state}, {o.send_date} {o.send_time}, {o.user_count:,} users)"
                                     for o in others[:3]) + ". Make sure users don’t get the email twice.")
        if others else "No other active run for this pilot and season.")

    # 6. Ticket.
    if modes()["jira"]:
        try:
            t = JiraClient().check(run.ticket, {"name": run.pilot_name, "pilot_id": run.pilot_id})
            add("Ticket", "warn" if t["warnings"] else "pass",
                " ".join(t["warnings"]) or f"{run.ticket}: {t['summary']} ({t['status']})")
        except ValidationError as e:
            add("Ticket", "fail", str(e))
        except IntegrationError as e:
            add("Ticket", "warn", f"Couldn’t check {run.ticket}: {e}")
    return checks


def _validation_summary(v: dict) -> str:
    fails = [c["name"] for c in v["checks"] if c["status"] == "fail"]
    warns = [c["name"] for c in v["checks"] if c["status"] == "warn"]
    if fails:
        return f"failed: {', '.join(fails)}" + (f" (warnings: {', '.join(warns)})" if warns else "")
    return "passed" + (f" with warnings: {', '.join(warns)}" if warns else "")


def _validation_md(run: Run) -> str:
    v = run.validation
    icon = {"pass": "✅", "warn": "⚠️", "fail": "❌"}
    rows = "\n".join(f"| {icon.get(c['status'], '')} | {c['name']} | {c['detail'].replace('|', '/')} |"
                     for c in v["checks"])
    head = "✅ **OpsHub validation passed**" if v["ok"] else "❌ **OpsHub validation failed — do not merge**"
    return (f"{head} (run `{run.run_id}`, {v['source']}, {v['at']})\n\n| | Check | Result |\n|---|---|---|\n{rows}\n\n"
            + ("OpsHub will merge this PR to master automatically." if v["ok"] and _flag("SEASONAL_AUTO_MERGE")
               else "Merge from the OpsHub Seasonal Email tab." if v["ok"]
               else "Fix the cause and create a new run in OpsHub; edits to this PR are re-checked automatically."))


def validate_run(run: Run, user: str, sb_user: Optional[str] = None, sb_password: Optional[str] = None) -> Run:
    """Validates the files where they are now:
      - open PR      -> the PR's files (and only those) at its current head
      - merged       -> the files on master, which is what Jenkins will run
      - no GitHub    -> the generated files (the PR itself can't be read)"""
    gh = GitHubClient()
    changed, pr_checks, is_open_pr = None, [], False
    expected = [run.script_name] + list(run.csv_files)
    prefix = f"{SCRIPTS_DIR()}/{run.folder}/"
    if run.pr_number is not None and modes()["github"]:
        info = gh.pr_info(run.pr_number)
        if not info["merged"]:
            if info["state"] != "open":
                raise ValidationError(f"PR #{run.pr_number} is closed.")
            is_open_pr = True
            source, ref = f"PR #{run.pr_number}", info["head_sha"]
            changed = gh.pr_files(run.pr_number)
            files = {c["path"][len(prefix):]: gh.read_blob(c["sha"]) for c in changed
                     if c["status"] != "removed" and c["path"].startswith(prefix)
                     and c["path"][len(prefix):] in expected}
            pr_checks.append({"name": "PR target", "status": "pass" if info["base"] == gh.base else "fail",
                              "detail": f"Merges into {info['base']} (expected {gh.base})"})
            m = info.get("mergeable")
            pr_checks.append({"name": "No merge conflicts",
                              "status": "pass" if m else "fail" if m is False else "warn",
                              "detail": "Can be merged" if m else "GitHub reports conflicts" if m is False
                              else "GitHub is still checking; validate again in a minute"})
        else:
            listing = gh.folder_files(run.folder)
            source = f"{gh.base} (what Jenkins runs)"
            ref = hashlib.sha1("".join(f"{n}:{listing.get(n)}" for n in expected).encode()).hexdigest()
            files = {n: gh.read_blob(listing[n]) for n in expected if n in listing}
    elif run.files_zip:
        source = "generated files (no GitHub token, so the PR itself isn’t read)"
        raw = store.get_blob(run.files_zip)
        ref = hashlib.sha1(raw).hexdigest()
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            files = {n.split("/")[-1]: z.read(n) for n in z.namelist()}
    else:
        raise ValidationError("This run has no files to validate.")

    checks = pr_checks + check_files(run, files, changed, sb_user, sb_password)
    ok = not any(c["status"] == "fail" for c in checks)
    run.validation = {"ok": ok, "at": _now(), "by": user, "source": source, "ref": ref, "checks": checks}
    run.note(f"Validation {_validation_summary(run.validation)} — {source}, by {user}.")
    store.save(run)
    if is_open_pr:
        gh.comment(run.pr_number, _validation_md(run))
    return run


def merge_run(run: Run, user: str, auto: bool = False) -> Run:
    """Merges the run's PR to master, only if the PR's current files passed validation."""
    if run.state != "PR_OPEN" or run.pr_number is None or not modes()["github"]:
        raise ValidationError("Only an open PR raised by OpsHub can be merged here.")
    gh = GitHubClient()
    info = gh.pr_info(run.pr_number)
    if info["merged"]:
        return refresh_run(run)
    if info["state"] != "open":
        raise ValidationError(f"PR #{run.pr_number} is closed.")
    v = run.validation
    if not v or v.get("ref") != info["head_sha"]:
        validate_run(run, user)        # PR changed (or never checked): check what will actually be merged
        v = run.validation
    if not v["ok"]:
        raise ValidationError(f"Validation {_validation_summary(v)}. The PR can’t be merged.")
    title = f"{run.pilot_name} {SEASON.get(run.event_type, run.event_type)} seasonal email – {run.ticket} (OpsHub {run.run_id})"
    run.merge_sha = gh.merge(run.pr_number, v["ref"], title)
    run.state, run.merged_by, run.merged_at = "READY", user, _now()
    run.note(f"PR #{run.pr_number} merged to {gh.base} by {user}" + (" automatically after validation" if auto else "") + ".")
    store.save(run)
    JiraClient().comment(run.ticket, _ticket_text(run, "Seasonal email PR validated and merged",
                                                  [f"PR: {run.pr_url}", f"Merged by: {user}"]))
    if _flag("SEASONAL_AUTO_TRIGGER"):
        try:
            trigger_run(run, "OpsHub (auto, after merge)")
        except (ValidationError, IntegrationError) as e:
            run.note(f"Automatic trigger didn’t run: {e} Trigger it from the tab.")
            store.save(run)
    return run


def _auto_merge(run: Run):
    """With SEASONAL_AUTO_MERGE=1: merge as soon as the PR's current files pass.
    Tried once per PR version, so a refused merge isn't retried every minute."""
    if not (_flag("SEASONAL_AUTO_MERGE") and run.state == "PR_OPEN" and run.validation
            and run.validation["ok"] and run.auto_merge_tried_ref != run.validation["ref"]):
        return
    run.auto_merge_tried_ref = run.validation["ref"]
    try:
        merge_run(run, "OpsHub (auto)", auto=True)
    except (ValidationError, IntegrationError) as e:
        run.note(f"Automatic merge didn’t happen: {e}")
        store.save(run)


def _add_to_run_history(run: Run):
    """Adds a finished run to OpsHub's Run History tab, once."""
    if run.logged_to_history or not RUN_HISTORY_WRITER or run.state not in ("SUCCESS", "FAILED", "ERROR"):
        return
    ok = run.state == "SUCCESS"
    try:
        RUN_HISTORY_WRITER({
            "user": run.triggered_by or run.created_by,
            "username": run.triggered_by or run.created_by,
            "type": "Seasonal Email",
            "ticket": run.ticket,
            "env": run.env,
            "queue": f"{run.jenkins_job} · {run.folder}/{run.script_name}",
            "measurement": run.event_type,
            "entries": run.user_count,
            "sent": run.user_count if ok else 0,
            "failed": 0 if ok else run.user_count,
            "status": "OK" if ok else "FAILED",
        })
        run.logged_to_history = True
        run.note("Added to Run History.")
    except Exception as e:
        log.warning("Couldn't add seasonal run %s to Run History: %s", run.run_id, e)
        run.note(f"Couldn’t add to Run History: {e}")


def refresh_run(run: Run) -> Run:
    try:
        if run.state == "PR_OPEN" and run.pr_number is not None:
            info = GitHubClient().pr_info(run.pr_number)
            if info["merged"]:
                run.state, run.merge_sha = "READY", info.get("merge_commit_sha")
                run.note("PR merged in GitHub. It’s validated again on master before the trigger.")
            elif info["state"] == "closed":
                run.state = "CANCELLED"
                run.note("PR closed without merging.")
            elif not run.validation or run.validation.get("ref") != info["head_sha"]:
                # new or changed PR content: check it again
                validate_run(run, "OpsHub" if run.validation else run.created_by)
                _auto_merge(run)
            else:
                _auto_merge(run)
        elif run.state == "QUEUED" and run.jenkins_queue_url:
            q = JenkinsClient().queue_status(run.jenkins_queue_url)
            if q.get("cancelled"):
                run.state, run.error = "FAILED", "Jenkins build was cancelled in the queue."
            elif q.get("executable"):
                run.jenkins_build_number = q["executable"]["number"]
                run.jenkins_build_url = q["executable"]["url"]
                run.state = "RUNNING"
                run.note(f"Jenkins build #{run.jenkins_build_number} started.")
        elif run.state == "RUNNING" and run.jenkins_build_url:
            b = JenkinsClient().build_status(run.jenkins_build_url)
            if not b.get("building"):
                ok = b.get("result") == "SUCCESS"
                run.state, run.finished_at = ("SUCCESS" if ok else "FAILED"), _now()
                if not ok:
                    run.error = f"Jenkins build finished with {b.get('result')}."
                run.note(f"Jenkins build #{run.jenkins_build_number}: {b.get('result')}.")
                JiraClient().comment(run.ticket, _ticket_text(
                    run, "Seasonal emails scheduled" if ok else "Seasonal email run failed",
                    [f"Jenkins build: {run.jenkins_build_url}"]))
                _add_to_run_history(run)
    except (ValidationError, IntegrationError, requests.RequestException) as e:
        run.note(f"Status check failed: {e}")
    store.save(run)
    return run


def mark_pr_merged(run: Run, user: str, pr_url: Optional[str]) -> Run:
    if run.state != "PR_OPEN" or run.pr_number is not None:
        raise ValidationError("This run’s PR is tracked automatically.")
    if pr_url:
        if not re.match(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+/?$", pr_url.strip()):
            raise ValidationError("Paste the PR link, for example https://github.com/bidgely/Utils/pull/17200.")
        run.pr_url = pr_url.strip()
    run.state = "READY"
    run.note(f"PR marked merged by {user}.")
    store.save(run)
    return run


def trigger_run(run: Run, user: str, ip_override: Optional[str] = None) -> Run:
    if run.state != "READY":
        raise ValidationError("Only runs whose PR is merged can be triggered.")
    if run.epoch < int(time.time()) + 60:
        raise ValidationError("The send time has passed. Create a new run with a new time.")
    # Pre-flight: check the files Jenkins will actually run (master), every time.
    validate_run(run, user)
    if not run.validation["ok"]:
        raise ValidationError(f"Not triggered — validation {_validation_summary(run.validation)} "
                              f"({run.validation['source']}). See the checks on the run.")
    cfg = env_cfg(run.env)
    loc = DevToolsLocator(run.env)
    ip = loc.resolve(ip_override)
    params = {"FOLDER": run.folder, "SCRIPT": run.script_name, "IP": f"{ip} {cfg['devtools_tag']}",
              "JIRA_REQUEST_ID": SREINFRA_ID()}
    if not SREINFRA_RE.match(params["JIRA_REQUEST_ID"]):
        raise IntegrationError("SEASONAL_SREINFRA_ID must look like SREINFRA-1234.")
    run.target_ip, run.target_tag = ip, cfg["devtools_tag"]
    run.triggered_by, run.triggered_at = user, _now()
    unverified = "" if loc.verified else " (typed in, not checked against AWS)"

    if not modes()["jenkins"]:
        run.manual_params = {"job_url": JenkinsClient().job_url(cfg["jenkins_job"]) + "build",
                             **params, "API_TOKEN": "leave as is (already saved in the job)"}
        run.state = "MANUAL"
        run.note(f"Jenkins parameters prepared for {cfg['jenkins_job']} on {ip}{unverified} by {user}.")
        store.save(run)
        return run

    # Each run-script-*-ps job stores its own API_TOKEN as the parameter's default,
    # so it's only sent when SEASONAL_API_TOKEN_<ENV> is set (to override it).
    if cfg["api_token"]:
        params = {**params, "API_TOKEN": cfg["api_token"]}
    run.jenkins_queue_url = JenkinsClient().trigger(cfg["jenkins_job"], params)
    run.state = "QUEUED"
    run.note(f"Triggered {cfg['jenkins_job']} on {ip}{unverified} by {user}.")
    store.save(run)
    JiraClient().comment(run.ticket, _ticket_text(run, "Seasonal email run triggered", [
        f"Jenkins job: {cfg['jenkins_job']} (FOLDER={run.folder}, SCRIPT={run.script_name})",
        f"DevTools server: {ip}", f"Triggered by: {user}"]))
    return run


def mark_result(run: Run, user: str, result: str, build_url: Optional[str]) -> Run:
    if run.state != "MANUAL":
        raise ValidationError("Only runs run by hand in Jenkins can be marked here.")
    if result not in ("SUCCESS", "FAILED"):
        raise ValidationError("Choose whether the build succeeded or failed.")
    if build_url:
        m = re.match(r"^https?://\S+/job/[\w.-]+/(\d+)/?$", build_url.strip())
        if not m:
            raise ValidationError("Paste the Jenkins build link, e.g. http://jenkins.bidgely.com/job/run-script-na-2-ps/1790/.")
        run.jenkins_build_url, run.jenkins_build_number = build_url.strip(), int(m.group(1))
    run.state, run.finished_at = result, _now()
    if result == "FAILED":
        run.error = "Jenkins build marked failed."
    run.note(f"Marked {result.lower()} by {user}" + (f" (build {run.jenkins_build_url})" if run.jenkins_build_url else "") + ".")
    _add_to_run_history(run)
    store.save(run)
    JiraClient().comment(run.ticket, _ticket_text(
        run, "Seasonal emails scheduled" if result == "SUCCESS" else "Seasonal email run failed",
        [f"Jenkins build: {run.jenkins_build_url}"] if run.jenkins_build_url else []))
    return run


def _ticket_text(run: Run, headline: str, extra: list) -> str:
    when = describe_epoch(run.epoch)
    labels = {"exclude_no_email": "no-email users excluded",
              "exclude_notifications_disabled": "notification-disabled users excluded",
              "exclude_test_users": "test users excluded"}
    f = [labels[k] for k, on in run.filters.items() if on and k in labels]
    return "\n".join([
        f"*{headline}* (OpsHub run {run.run_id})",
        f"Pilot: {run.pilot_name} ({run.pilot_id}), {env_cfg(run.env)['script_env']}",
        f"Event: {run.event_type}",
        f"Send at: {when['ist']} ({when['utc']})",
        f"Users: {run.user_count:,} from {run.user_source}" + (f" ({', '.join(f)})" if f else ""),
        f"Skip subscription check: {'yes' if run.skip_subscription_check else 'no'}",
        f"Files: {SCRIPTS_DIR()}/{run.folder}/{run.script_name}",
        f"Created by: {run.created_by}",
    ] + extra)


# ─── Background poller ──────────────────────────────────────────────────────

_poller_started = False


def start_poller(interval: int = None):
    global _poller_started
    if _poller_started:
        return
    _poller_started = True
    interval = interval or int(_env("SEASONAL_POLL_SECONDS", "60"))

    def loop():
        while True:
            try:
                for r in store.list(limit=200):
                    if r.state in POLLED_STATES:
                        refresh_run(r)
            except Exception:
                log.exception("Seasonal email poller error")
            time.sleep(interval)

    threading.Thread(target=loop, name="seasonal-email-poller", daemon=True).start()


# ─── Routes (registered by server.py with OpsHub's own access decorator) ───

# ─── Setup status (shown at the top of the tab) ───────────────────────────
# Each item's status is worked out from the server's settings, so the panel turns
# green by itself as access is added. Never returns a secret, only yes/no.

_SETUP_CACHE = {"at": 0.0, "data": None}
_SETUP_LOCK = threading.Lock()
SETUP_OPEN_QUESTIONS = [
    {"title": "Hotfix windows (1:30, 5:00, 8:30)",
     "detail": "Confirm with Prabu whether the hotfix jobs also run scripts in prod-one-time-scripts/<date>/. "
               "If they do, a merged seasonal script could run twice (hotfix job + OpsHub trigger). "
               "Keep auto-merge off until this is answered.",
     "owner": "Atul + Prabu Madhesan"},
    {"title": "First test run per environment",
     "detail": "One run per environment with an uploaded test-user list before the first full send.",
     "owner": "PS"},
    {"title": "Manager approval",
     "detail": "Not built. Decide whether a Delivery/PS Manager must approve before the merge.",
     "owner": "Atul"},
]


def _devtools_status() -> dict:
    """Live check of each environment's DevTools server lookup (cached 5 min)."""
    from concurrent.futures import ThreadPoolExecutor, wait

    def one(code):
        try:
            ips = DevToolsLocator(code).live_ips()
            return {"ok": True, "detail": f"{len(ips)} live server{'s' if len(ips) != 1 else ''}" if ips
                    else "Lookup works; no server running right now"}
        except Exception as e:
            msg = str(e)
            return {"ok": False, "detail": "No AWS read access to this account" if
                    re.search(r"AccessDenied|UnauthorizedOperation|AuthFailure|not authorized|credentials", msg, re.I)
                    else msg[:160]}

    ex = ThreadPoolExecutor(max_workers=len(ENVIRONMENTS))
    futs = {c: ex.submit(one, c) for c in ENVIRONMENTS}
    wait(list(futs.values()), timeout=12)
    ex.shutdown(wait=False)
    return {c: (f.result() if f.done() else {"ok": False, "detail": "Lookup timed out"}) for c, f in futs.items()}


def setup_status(force: bool = False) -> dict:
    with _SETUP_LOCK:
        if not force and _SETUP_CACHE["data"] and time.time() - _SETUP_CACHE["at"] < 300:
            return _SETUP_CACHE["data"]
    m = modes()
    has = lambda k: bool(_env(k))
    try:
        import starburst_ids
        sb = {c: v["configured"] for c, v in starburst_ids.get_status().items() if c in ENVIRONMENTS}
    except Exception:
        sb = {c: False for c in ENVIRONMENTS}
    dt = _devtools_status()
    merge_user = has("SEASONAL_GITHUB_MERGE_TOKEN")

    def item(title, status, detail, owner=None, meanwhile=None):
        return {"title": title, "status": status, "detail": detail, "owner": owner, "meanwhile": meanwhile}

    sb_missing = [c for c, ok in sb.items() if not ok]
    dt_missing = [c for c, v in dt.items() if not v["ok"]]
    items = [
        item("Seasonal Email tab", "done", "Form, run tracking, Audit, Jenkins console, Run History (admin + PS)."),
        item("Script and user list generation", "done",
             f"<pilot>_<season>.sh + .csv (UUIDs only) in {SCRIPTS_DIR()}/<date>/, epoch from IST time."),
        item("User list from Starburst", "done" if not sb_missing else "partial",
             "Shared Starburst login set for all environments." if not sb_missing else
             f"No shared login for {', '.join(sb_missing)}: a personal Starburst login is needed on the form there.",
             None if not sb_missing else "Atul"),
        item("Validation before merge and before trigger", "done",
             "Script, send time, user list, pilot membership (Starburst sample), PR contents. Posted on the PR."),
        item("Branch + PR to master", "done" if m["github"] else "needed",
             "OpsHub creates the branch and raises the Utils PR." if m["github"] else
             "Needs a GitHub token for bidgely/Utils (SEASONAL_GITHUB_TOKEN).",
             None if m["github"] else "DevOps / SRE",
             None if m["github"] else "Download the files and raise the PR by hand, then Mark PR Merged."),
        item("Merge user for master", "done" if merge_user else "needed",
             "Merge user set (SEASONAL_GITHUB_MERGE_TOKEN)." if merge_user else
             "A GitHub user allowed to merge to master despite branch protection, as discussed on 8 Dec.",
             None if merge_user else "Prabu Madhesan (SRE)",
             None if merge_user else "Merge to master works only if the PR token's user may merge; otherwise merge in GitHub after validation passes."),
        item("Automatic merge after validation", "done" if _flag("SEASONAL_AUTO_MERGE") else "needed",
             "On (SEASONAL_AUTO_MERGE=1)." if _flag("SEASONAL_AUTO_MERGE") else
             "Turn on SEASONAL_AUTO_MERGE=1 once the merge user is set and the hotfix question is answered.",
             None if _flag("SEASONAL_AUTO_MERGE") else "Atul",
             None if _flag("SEASONAL_AUTO_MERGE") else "Click Merge to master on the run."),
        item("Jenkins trigger via API", "done" if m["jenkins"] else "needed",
             "OpsHub calls run-script-<env>-ps with FOLDER, SCRIPT, IP, JIRA_REQUEST_ID." if m["jenkins"] else
             "Needs a Jenkins service user + API token that can build the 4 run-script-*-ps jobs.",
             None if m["jenkins"] else "DevOps (Anvar Shahith)",
             None if m["jenkins"] else "OpsHub shows the parameter values to copy into the Jenkins job; then Mark Scheduled / Failed."),
        item("Automatic trigger after merge", "done" if _flag("SEASONAL_AUTO_TRIGGER") else "needed",
             "On (SEASONAL_AUTO_TRIGGER=1)." if _flag("SEASONAL_AUTO_TRIGGER") else
             "Turn on SEASONAL_AUTO_TRIGGER=1 after the Jenkins user is set and a test run has worked.",
             None if _flag("SEASONAL_AUTO_TRIGGER") else "Atul",
             None if _flag("SEASONAL_AUTO_TRIGGER") else "Click Trigger Jenkins on the run."),
        item("Live DevTools IP lookup", "done" if not dt_missing else "partial" if len(dt_missing) < len(dt) else "needed",
             " · ".join(f"{c}: {'✓ ' if v['ok'] else '✕ '}{v['detail']}" for c, v in dt.items()),
             None if not dt_missing else "DevOps (read-only EC2 role for " + ", ".join(dt_missing) + "; ticket by Atul)",
             None if not dt_missing else "Type the DevTools IP when triggering (marked as not verified)."),
        item("Ticket updates in Jira", "done" if m["jira"] else "optional",
             "Ticket checked and commented at each step." if m["jira"] else
             "Optional: a Jira account to check the ticket and post updates (SEASONAL_JIRA_EMAIL / TOKEN).",
             None, None if m["jira"] else "Ticket format is checked only."),
    ]
    data = {"items": items, "open_questions": SETUP_OPEN_QUESTIONS, "checked_at": _now(),
            "ready": sum(i["status"] == "done" for i in items),
            "total": sum(i["status"] != "optional" for i in items) }
    with _SETUP_LOCK:
        _SETUP_CACHE.update(at=time.time(), data=data)
    return data


def register_routes(app, guard, get_user: Callable[[], str], ec2_client_factory=None,
                    run_history_writer=None, poll: bool = True):
    """guard = admin_or_ps_required (same access as HER Revocation).
    run_history_writer(entry) adds a finished run to the shared Run History tab."""
    from flask import jsonify, request, send_file
    global EC2_CLIENT_FACTORY, RUN_HISTORY_WRITER
    if ec2_client_factory:
        EC2_CLIENT_FACTORY = ec2_client_factory
    if run_history_writer:
        RUN_HISTORY_WRITER = run_history_writer

    def handle(fn):
        def inner(*a, **kw):
            try:
                return fn(*a, **kw)
            except ValidationError as e:
                return jsonify({"status": "error", "message": str(e)}), 400
            except IntegrationError as e:
                log.warning("Seasonal email: %s", e)
                return jsonify({"status": "error", "message": str(e)}), 502
        inner.__name__ = f"seasonal_{fn.__name__}"
        return guard(inner)

    def run_json(run):
        return jsonify({"status": "ok", "run": asdict(run)})

    def upload_bytes():
        f = request.files.get("user_file")
        return f.read() if f else None

    @handle
    def config():
        pilots = sorted(load_profiles().values(), key=lambda p: p["name"])
        try:
            import starburst_ids
            sb = {c: v["configured"] for c, v in starburst_ids.get_status().items()}
        except Exception:
            sb = {}
        return jsonify({"status": "ok", "environments": {c: env_cfg(c)["script_env"] for c in ENVIRONMENTS},
                        "event_types": EVENT_TYPES, "pilots": pilots, "modes": modes(),
                        "dry_run": _flag("SEASONAL_DRY_RUN"), "scripts_dir": SCRIPTS_DIR(),
                        "auto_merge": _flag("SEASONAL_AUTO_MERGE"), "auto_trigger": _flag("SEASONAL_AUTO_TRIGGER"),
                        "starburst_shared_login": sb})

    @handle
    def setup():
        return jsonify({"status": "ok", **setup_status(force=request.args.get("refresh") == "1")})

    @handle
    def do_preview():
        return jsonify({"status": "ok", **preview(request.form.to_dict(), upload_bytes())})

    @handle
    def do_count():
        return jsonify({"status": "ok", **count_users(request.form.to_dict())})

    @handle
    def create():
        return run_json(create_run(request.form.to_dict(), upload_bytes(), get_user()))

    @handle
    def list_runs():
        return jsonify({"status": "ok", "runs": [asdict(r) for r in store.list()]})

    @handle
    def get_run(run_id):
        return run_json(store.get(run_id))

    @handle
    def refresh(run_id):
        return run_json(refresh_run(store.get(run_id)))

    @handle
    def target(run_id):
        run = store.get(run_id)
        loc = DevToolsLocator(run.env)
        try:
            ips, err = loc.live_ips(), None
        except IntegrationError as e:
            ips, err = [], f"{e} Enter the IP in the IP box."
        return jsonify({"status": "ok", "ips": ips, "error": err, "tag": loc.cfg["devtools_tag"],
                        "job": loc.cfg["jenkins_job"]})

    @handle
    def devtools():
        loc = DevToolsLocator(request.args.get("env", ""))
        try:
            ips, err = loc.live_ips(), None
        except IntegrationError as e:
            ips, err = [], str(e)
        return jsonify({"status": "ok", "env": loc.cfg["code"], "region": loc.cfg["aws_region"],
                        "tag": loc.cfg["devtools_tag"], "ips": ips, "error": err})

    @handle
    def trigger(run_id):
        body = request.get_json(silent=True) or {}
        return run_json(trigger_run(store.get(run_id), get_user(), body.get("ip_override")))

    @handle
    def validate(run_id):
        body = request.get_json(silent=True) or {}
        run = validate_run(store.get(run_id), get_user(), body.get("sb_user"), body.get("sb_password"))
        _auto_merge(run)
        return run_json(run)

    @handle
    def merge(run_id):
        return run_json(merge_run(store.get(run_id), get_user()))

    @handle
    def pr_merged(run_id):
        body = request.get_json(silent=True) or {}
        return run_json(mark_pr_merged(store.get(run_id), get_user(), body.get("pr_url")))

    @handle
    def mark(run_id):
        body = request.get_json(silent=True) or {}
        return run_json(mark_result(store.get(run_id), get_user(), body.get("result", ""), body.get("build_url")))

    @handle
    def console(run_id):
        run = store.get(run_id)
        text = JenkinsClient().console(run.jenkins_build_url) if run.jenkins_build_url and modes()["jenkins"] else ""
        return jsonify({"status": "ok", "console": text})

    @handle
    def files(run_id):
        run = store.get(run_id)
        if not run.files_zip:
            raise ValidationError("This run’s files were committed to GitHub directly.")
        return send_file(io.BytesIO(store.get_blob(run.files_zip)), mimetype="application/zip",
                         as_attachment=True, download_name=f"{run.folder}_{run.script_name[:-3]}.zip")

    routes = [
        ("/api/seasonal/config", config, ["GET"]),
        ("/api/seasonal/preview", do_preview, ["POST"]),
        ("/api/seasonal/count", do_count, ["POST"]),
        ("/api/seasonal/runs", create, ["POST"]),
        ("/api/seasonal/runs", list_runs, ["GET"]),
        ("/api/seasonal/runs/<run_id>", get_run, ["GET"]),
        ("/api/seasonal/runs/<run_id>/refresh", refresh, ["POST"]),
        ("/api/seasonal/runs/<run_id>/target", target, ["GET"]),
        ("/api/seasonal/devtools", devtools, ["GET"]),
        ("/api/seasonal/runs/<run_id>/trigger", trigger, ["POST"]),
        ("/api/seasonal/setup", setup, ["GET"]),
        ("/api/seasonal/runs/<run_id>/validate", validate, ["POST"]),
        ("/api/seasonal/runs/<run_id>/merge", merge, ["POST"]),
        ("/api/seasonal/runs/<run_id>/pr-merged", pr_merged, ["POST"]),
        ("/api/seasonal/runs/<run_id>/mark", mark, ["POST"]),
        ("/api/seasonal/runs/<run_id>/console", console, ["GET"]),
        ("/api/seasonal/runs/<run_id>/files", files, ["GET"]),
    ]
    for rule, view, methods in routes:
        app.add_url_rule(rule, endpoint=f"{view.__name__}_{methods[0].lower()}", view_func=view, methods=methods)
    if poll:
        start_poller()
