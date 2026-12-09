"""
PS Daily Operations Dashboard — Jira data source for the OpsHub "PS Dashboard" tab.

Runs the Jira filters behind the original dashboard
(https://bidgely.atlassian.net/jira/dashboards/21793) and returns tickets + counts
as JSON. server.py exposes it at GET /api/ps-dashboard.

Besides the filter lists it also builds the "All open tickets by owner" table:
every open ticket in the All SD Tickets filter per assignee, split into
Incident / Service Request / Utility Task / Other, plus each person's count of
open tickets on all other boards ("internal").

Config (env vars — add to the `opshub-secrets` Kubernetes secret, which the
deployment already loads with envFrom):
    JIRA_EMAIL   - Atlassian account email the API token belongs to
                   (ideally a shared/service account that can see all the filters)
    JIRA_TOKEN   - Atlassian API token for that account
    JIRA_SITE    - OPTIONAL, defaults to https://bidgely.atlassian.net

Results are cached for CACHE_TTL seconds and shared by every viewer, so any number
of open dashboards costs at most one round of Jira calls per CACHE_TTL.
"""

import os
import time
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import requests

log = logging.getLogger(__name__)

JIRA_SITE = os.environ.get('JIRA_SITE', 'https://bidgely.atlassian.net').rstrip('/')
CACHE_TTL = 30             # seconds a result is reused for everyone
MIN_FORCE_SECONDS = 5      # "Refresh now" can't hit Jira more often than this
INTERNAL_TTL = 300         # per-person "other boards" counts change slowly: refresh every 5 min
PAGE_SIZE = 100
MAX_ISSUES = 500           # per list; counts stay exact beyond this
HTTP_TIMEOUT = 25
FIELDS = ['summary', 'priority', 'status', 'assignee', 'created', 'issuetype']

SD_FILTER = '(ranjeet) All SD Tickets'
JQL_SD = 'filter in ("%s")' % SD_FILTER
JQL_OPEN = JQL_SD + ' AND statusCategory != Done'
JQL_NOT_SD_OPEN = 'NOT ' + JQL_SD + ' AND statusCategory != Done'

# Open BII incidents (project 19255), excluding ones pending on CSM/utility and the
# automated BRE email-monitoring tickets. Same query as the "BII – Open" view.
BII_OPEN_JQL = (
    'project = 19255 AND status not in ("Pending Utility Information", "Pending with CSM", '
    'Declined, Closed, Cancelled, Resolved) AND NOT (labels = Revamped_BRE_Email_Monitoring '
    'AND reporter = 712020:c61697c5-092e-451f-b392-f3f947c61023 AND status != "Under investigation")'
)

# Product Support + Customer Success (Jira account ids). The owner table shows only these people,
# plus unassigned tickets; anyone from another team is left out. Update when the team changes.
PS_MEMBERS = {
    '712020:c61697c5-092e-451f-b392-f3f947c61023': 'Ranjeet Verma',
    '632800d4140ba0bf6517ab2d': 'Atul Kathavate',
    '612708b5129802006aee2e9b': 'Darshit Pandey',
    '612715e6fc550900710c72cb': 'Hemant Bonde',
    '61761fa03e3753006fe4936e': 'Chaitanya Thulasi',
    '712020:de221592-b08a-494c-bce3-ecf85e9e9690': 'Guru Prasad Tarasia',
    '712020:28c9e514-906d-43b4-9dd9-1bb776708e8e': 'Pavan Kumar Shetty',
    '61483e5976e34d006949f9a1': 'Ayush',
    '6180c65c860f78006b96c59d': 'Jithin Jose',
    '712020:a7ba23ce-8dbc-4e62-b3f7-d53840a49256': 'Himangshu Borah',
    '712020:26df4089-a4d0-4dff-88fa-9bf5ff8a1978': 'Muni Yaswanth Pasupulati',
}
# Customer Success (CSMs) -- they raise and follow up tickets with Product Support.
# Shown in the owner table, but without the "internal other boards" count.
CSM_MEMBERS = {
    '5fa0e1d89e35e50068a0ec05': 'Hannah Courtney',
    '712020:f443f614-fa37-4cb3-9836-3a5d1e03a0b9': 'Katrina Edgington',
    '712020:dd82ec8d-1870-4c1f-b48d-bb982eb8d062': 'Janette Sticher',
    '61f0035b6fa12a007043ee26': 'Jordan Ardakanian',
    '712020:334f4344-82d4-499a-b90b-13afa9202e5f': 'Sylara Marie Cruz',
    '712020:7c5db143-9254-4de0-9535-02ca81d9ff70': 'Zachary Miles',
    '712020:49f12c8d-9b17-4299-bee7-985de882db05': 'Caleb Longbons',
    '712020:7acce927-fefa-45c6-a2a4-4fa1a54c75ce': 'Keelin Kelly',
    '636a1dcbc383ad8421463ffa': 'Erlind Dhami',
    '63617d3476b91b62562f3d4c': 'Meredith Mcgowan',
}
PS_TEAM = dict(PS_MEMBERS, **CSM_MEMBERS)
PS_TEAM_CLAUSE = ' AND (assignee in (%s) OR assignee is EMPTY)' % ','.join('"%s"' % i for i in PS_TEAM)

# Each entry is a saved Jira filter ('id') or a JQL query ('key' + 'jql').
FILTERS = [
    # ── Action needed ──
    {'id': 34518, 'name': 'Unassigned',           'section': 'action'},
    {'id': 46986, 'name': 'Action – Blocker',     'section': 'action'},
    {'id': 46987, 'name': 'Action – Critical',    'section': 'action'},
    {'id': 46988, 'name': 'Action – Normal',      'section': 'action'},
    {'id': 46990, 'name': 'BII – Open',           'section': 'action'},
    {'key': 'bii-blocker',  'name': 'BII – Blocker',  'section': 'action', 'jql': BII_OPEN_JQL + ' AND priority = Blocker'},
    {'key': 'bii-critical', 'name': 'BII – Critical', 'section': 'action', 'jql': BII_OPEN_JQL + ' AND priority = Critical'},
    {'id': 46984, 'name': 'Created in last 24h',  'section': 'action'},
    {'id': 47001, 'name': 'Aging queue (all action)', 'section': 'action'},
    # ── Pending on others ──
    {'id': 46991, 'name': 'Pending – Blocker',    'section': 'pending'},
    {'id': 46992, 'name': 'Pending – Critical',   'section': 'pending'},
    {'id': 46993, 'name': 'Pending – Normal',     'section': 'pending'},
    {'id': 46994, 'name': 'BII – Pending',        'section': 'pending'},
    # ── Monitoring ──
    {'id': 45225, 'name': 'Queue stuck',          'section': 'monitoring'},
    {'id': 40966, 'name': 'Ingestion gap',        'section': 'monitoring'},
    {'id': 46982, 'name': 'HER',                  'section': 'monitoring'},
    {'id': 46983, 'name': 'BRE',                  'section': 'monitoring'},
    {'id': 45357, 'name': 'NISC onboarding',      'section': 'monitoring'},
    {'id': 41065, 'name': 'Missing files',        'section': 'monitoring'},
]


class NotConfigured(Exception):
    """JIRA_EMAIL / JIRA_TOKEN are not set."""


_cache = {'data': None, 'at': 0.0}
_lock = threading.Lock()
_internal = {}          # assigneeId -> (count, fetched_at)
_internal_lock = threading.Lock()


def _auth():
    email = os.environ.get('JIRA_EMAIL', '').strip()
    token = os.environ.get('JIRA_TOKEN', '').strip()
    if not email or not token:
        raise NotConfigured('JIRA_EMAIL / JIRA_TOKEN are not set on the server')
    return (email, token)


def _post(path, body, auth):
    r = requests.post(
        JIRA_SITE + path, json=body, auth=auth, timeout=HTTP_TIMEOUT,
        headers={'Accept': 'application/json'},
    )
    r.raise_for_status()
    return r.json()


def _link(jql):
    return '%s/issues/?jql=%s' % (JIRA_SITE, quote(jql, safe=''))


def _row(issue):
    f = issue.get('fields') or {}
    a = f.get('assignee') or {}
    return {
        'key': issue.get('key'),
        'summary': f.get('summary') or '',
        'priority': (f.get('priority') or {}).get('name') or '',
        'status': (f.get('status') or {}).get('name') or '',
        'type': (f.get('issuetype') or {}).get('name') or '',
        'assignee': a.get('displayName') or 'Unassigned',
        'assigneeId': a.get('accountId') or '',
        'created': f.get('created'),
    }


def _search_all(jql, auth):
    """Return (rows, count, truncated). count stays exact even when rows are capped."""
    issues, token, last = [], None, False
    while len(issues) < MAX_ISSUES:
        body = {'jql': jql, 'fields': FIELDS, 'maxResults': PAGE_SIZE}
        if token:
            body['nextPageToken'] = token
        j = _post('/rest/api/3/search/jql', body, auth)
        issues.extend(_row(i) for i in j.get('issues', []))
        token = j.get('nextPageToken')
        last = bool(j.get('isLast')) or not token
        if last:
            break
    count, truncated = len(issues), not last
    if truncated:
        try:
            count = int(_post('/rest/api/3/search/approximate-count', {'jql': jql}, auth).get('count', count))
        except Exception:
            log.warning('Jira count failed for: %s', jql[:80])
    return issues, count, truncated


def _count(jql, auth):
    return int(_post('/rest/api/3/search/approximate-count', {'jql': jql}, auth).get('count', 0))


def _err(e):
    resp = getattr(e, 'response', None)
    return 'Jira returned %s' % resp.status_code if resp is not None else 'Could not reach Jira'


def _fetch_filter(flt, auth):
    if flt.get('jql'):
        jql = flt['jql']
        url = '%s/issues/?jql=%s' % (JIRA_SITE, quote(jql))
    else:
        jql = 'filter = %d' % flt['id']
        url = '%s/issues/?filter=%d' % (JIRA_SITE, flt['id'])
    out = {'id': flt.get('id') or flt['key'], 'url': url, 'name': flt['name'], 'section': flt['section'],
           'count': 0, 'issues': [], 'error': None, 'truncated': False}
    try:
        out['issues'], out['count'], out['truncated'] = _search_all(jql, auth)
    except Exception as e:
        # Never leak the token/URL: log the detail, show only a short reason.
        log.warning('PS dashboard: filter %s failed: %s', out['id'], e)
        out['error'] = _err(e)
    return out


def _internal_counts(ids, auth):
    """Open tickets per person on boards outside the SD filter (cached INTERNAL_TTL)."""
    now = time.time()
    with _internal_lock:
        stale = [i for i in ids if i not in _internal or now - _internal[i][1] > INTERNAL_TTL]

    def one(i):
        try:
            return i, _count(JQL_NOT_SD_OPEN + ' AND assignee = "%s"' % i, auth)
        except Exception as e:
            log.warning('PS dashboard: internal count failed: %s', e)
            return i, None

    if stale:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for i, c in ex.map(one, stale):
                if c is not None:
                    with _internal_lock:
                        _internal[i] = (c, time.time())
    with _internal_lock:
        return {i: _internal[i][0] for i in ids if i in _internal}


def _own(aid):
    return ' AND assignee = "%s"' % aid if aid else ' AND assignee is EMPTY'


def _fetch_owners(auth):
    """All open SD tickets per assignee, split by type, + their other-board counts."""
    issues, _, truncated = _search_all(JQL_OPEN + PS_TEAM_CLAUSE, auth)
    issues = [t for t in issues if not t['assigneeId'] or t['assigneeId'] in PS_TEAM]
    total = len(issues)
    by = {}
    for t in issues:
        o = by.setdefault(t['assigneeId'], {
            'assignee': t['assignee'], 'assigneeId': t['assigneeId'],
            'incident': 0, 'sr': 0, 'utility_task': 0, 'other': 0, 'total': 0})
        k = {'Incident': 'incident', 'Service Request': 'sr', 'Utility Task': 'utility_task'}.get(t['type'], 'other')
        o[k] += 1
        o['total'] += 1
    owners = sorted(by.values(), key=lambda o: (-o['total'], o['assignee']))
    # "Internal" (open tickets on other boards) is only tracked for the Product Support team
    ids = [o['assigneeId'] for o in owners if o['assigneeId'] in PS_MEMBERS]
    internal = _internal_counts(ids, auth) if ids else {}

    def with_links(o, base_jql, internal_jql, internal_count):
        o = dict(o)
        o['internal'] = internal_count
        o['links'] = {
            'incident': _link(base_jql + ' AND issuetype = "Incident"'),
            'sr': _link(base_jql + ' AND issuetype = "Service Request"'),
            'utility_task': _link(base_jql + ' AND issuetype = "Utility Task"'),
            'other': _link(base_jql + ' AND issuetype not in ("Incident","Service Request","Utility Task")'),
            'total': _link(base_jql),
            'internal': _link(internal_jql) if internal_jql else None,
        }
        return o

    rows = []
    for o in owners:
        aid = o['assigneeId']
        rows.append(with_links(o, JQL_OPEN + _own(aid),
                               JQL_NOT_SD_OPEN + _own(aid) if aid in PS_MEMBERS else None,
                               internal.get(aid) if aid in PS_MEMBERS else None))
    all_row = {'assignee': 'All owners', 'assigneeId': '',
               'incident': sum(o['incident'] for o in owners), 'sr': sum(o['sr'] for o in owners),
               'utility_task': sum(o['utility_task'] for o in owners), 'other': sum(o['other'] for o in owners),
               'total': sum(o['total'] for o in owners)}
    if ids:
        id_list = ','.join('"%s"' % i for i in ids)
        all_internal_jql = JQL_NOT_SD_OPEN + ' AND assignee in (%s)' % id_list
        all_internal = sum(internal.get(i, 0) for i in ids)
    else:
        all_internal_jql, all_internal = None, None
    return {'rows': rows, 'all': with_links(all_row, JQL_OPEN + PS_TEAM_CLAUSE, all_internal_jql, all_internal),
            'total': total, 'truncated': truncated, 'error': None}


def _fetch_all():
    auth = _auth()
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(lambda f: _fetch_filter(f, auth), FILTERS))
    if all(r['error'] for r in results):
        raise RuntimeError(results[0]['error'])
    try:
        owners = _fetch_owners(auth)
    except Exception as e:
        log.warning('PS dashboard: owners table failed: %s', e)
        owners = {'rows': [], 'all': None, 'total': 0, 'truncated': False, 'error': _err(e)}
    return {'site': JIRA_SITE, 'updated': int(time.time() * 1000), 'filters': results, 'owners': owners, 'team': list(PS_TEAM)}


def get_data(force=False):
    """Cached dashboard data. Everyone shares one fetch per CACHE_TTL seconds."""
    ttl = MIN_FORCE_SECONDS if force else CACHE_TTL

    def fresh():
        return _cache['data'] is not None and (time.time() - _cache['at']) < ttl

    if fresh():
        return _cache['data']
    with _lock:
        if fresh():
            return _cache['data']
        data = _fetch_all()
        _cache['data'], _cache['at'] = data, time.time()
        return data
