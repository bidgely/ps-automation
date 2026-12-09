// ============ NISC Onboarding JS ============
// Insert anywhere near switchTab() - order doesn't matter, these are
// independent functions.

async function niscFetchJSON(url, options) {
  const resp = await fetch(url, options);
  const data = await resp.json();
  return { ok: resp.ok, data };
}

async function niscSaveToken() {
  const token = document.getElementById('nisc-token-input').value.trim();
  const statusEl = document.getElementById('nisc-token-status');
  if (!token) { statusEl.textContent = 'Enter a token first.'; return; }
  statusEl.textContent = 'Saving...';
  const { ok, data } = await niscFetchJSON('/api/nisc/token', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  });
  statusEl.textContent = ok ? 'Token saved.' : ('Error: ' + (data.message || 'unknown'));
  document.getElementById('nisc-token-input').value = ''; // never leave it visible
}

async function niscCheckTokenStatus() {
  const statusEl = document.getElementById('nisc-token-status');
  statusEl.textContent = 'Checking...';
  const { ok, data } = await niscFetchJSON('/api/nisc/token/status');
  statusEl.textContent = ok
    ? (data.has_token ? 'A token is currently saved.' : 'No token saved yet.')
    : ('Error: ' + (data.message || 'unknown'));
}

function niscTicketKey() {
  return document.getElementById('nisc-ticket-key').value.trim();
}

async function niscParseTicket() {
  const key = niscTicketKey();
  const summary = document.getElementById('nisc-summary').value;
  const description = document.getElementById('nisc-description').value;
  const resultEl = document.getElementById('nisc-parse-result');
  if (!key) { resultEl.textContent = 'Enter a ticket key first.'; return; }
  resultEl.textContent = 'Parsing...';
  const { data } = await niscFetchJSON(`/api/nisc/tickets/${encodeURIComponent(key)}/parse`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ description, summary }),
  });
  resultEl.textContent = JSON.stringify(data, null, 2);
}

async function niscCreateCluster() {
  const key = niscTicketKey();
  const dryRun = document.getElementById('nisc-cluster-dry-run').checked;
  const resultEl = document.getElementById('nisc-cluster-result');
  if (!key) { resultEl.textContent = 'Enter a ticket key first.'; return; }
  resultEl.textContent = 'Creating cluster' + (dryRun ? ' (dry run)...' : ' (LIVE)...');
  const { data } = await niscFetchJSON(`/api/nisc/tickets/${encodeURIComponent(key)}/create-cluster`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ dry_run: dryRun }),
  });
  resultEl.textContent = JSON.stringify(data, null, 2);
}

async function niscMapCluster() {
  const key = niscTicketKey();
  const dryRun = document.getElementById('nisc-cluster-dry-run').checked;
  const resultEl = document.getElementById('nisc-cluster-result');
  if (!key) { resultEl.textContent = 'Enter a ticket key first.'; return; }
  resultEl.textContent = 'Mapping cluster' + (dryRun ? ' (dry run)...' : ' (LIVE)...');
  const { data } = await niscFetchJSON(`/api/nisc/tickets/${encodeURIComponent(key)}/map-cluster`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ dry_run: dryRun }),
  });
  resultEl.textContent = JSON.stringify(data, null, 2);
}

async function niscGetConfigsByClusterId() {
  const clusterId = document.getElementById('nisc-raw-cluster-id').value.trim();
  const resultEl = document.getElementById('nisc-configs-result');
  if (!clusterId) { resultEl.textContent = 'Paste a clusterId first.'; return; }
  resultEl.textContent = 'Fetching...';
  const { data } = await niscFetchJSON(`/api/nisc/cluster-configs/${encodeURIComponent(clusterId)}`);
  resultEl.textContent = JSON.stringify(data, null, 2);
}

async function niscGetConfigsByTicket() {
  const key = niscTicketKey();
  const resultEl = document.getElementById('nisc-configs-result');
  if (!key) { resultEl.textContent = 'Enter a ticket key first.'; return; }
  resultEl.textContent = 'Fetching...';
  const { data } = await niscFetchJSON(`/api/nisc/tickets/${encodeURIComponent(key)}/cluster-configs`);
  resultEl.textContent = JSON.stringify(data, null, 2);
}

async function niscDiffConfigs() {
  const key = niscTicketKey();
  const resultEl = document.getElementById('nisc-configs-result');
  if (!key) { resultEl.textContent = 'Enter a ticket key first.'; return; }
  resultEl.textContent = 'Comparing against target spec...';
  const { data } = await niscFetchJSON(`/api/nisc/tickets/${encodeURIComponent(key)}/cluster-configs/diff`);
  resultEl.textContent = JSON.stringify(data, null, 2);
}
