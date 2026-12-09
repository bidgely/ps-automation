# NISC Onboarding - Phase 1b (matches your real server.py / index.html)

The earlier Blueprint-based scaffold (first zip) assumed the wrong shape for
this codebase. This replaces it. Do the cleanup + unzip + edits below.

## 1. Delete the now-wrong files from your checkout

    cd /Users/hemant/ps-automation/opshub/nisc_onboarding
    rm -rf store templates

(`store/s3_store.py` is replaced by the flatter `store.py` in this drop;
`templates/` doesn't apply since index.html isn't Jinja-rendered.)

## 2. Unzip this drop (overwrites __init__.py, routes.py; adds store.py,
   the new test_scaffold.py)

    cd /Users/hemant/ps-automation/opshub
    unzip -o ~/Downloads/nisc_onboarding_phase1b.zip -d .

## 3. Edit server.py - two small additions

Near the top, with your other imports (after Flask/boto3 imports, anywhere
before `app = Flask(...)` is fine):

    from nisc_onboarding.routes import register_nisc_routes

Right after this existing line (around line 105):

    app = Flask(__name__, static_folder='.')

add:

    register_nisc_routes(app)

That's it for server.py - no blueprint registration, no new decorators;
register_nisc_routes just attaches plain @app.route(...) functions to the
same `app` object everything else uses.

## 4. Edit index.html - three additions

a) New nav tab. Find this block (around line 528):

    <div class="nav-tab" data-tab="runbook" onclick="switchTab('runbook')">
      <span class="tab-icon">✦</span> Runbook Creation
    </div>

Add right after it (still before the admin-tab div):

    <div class="nav-tab" data-tab="nisc" onclick="switchTab('nisc')">
      <span class="tab-icon">⬡</span> NISC Onboarding
    </div>

b) New page panel. Find any existing `<div class="page" id="page-runbook">`
block and add this right after its closing `</div>`:

    <div class="page" id="page-nisc">
      <h2>NISC Onboarding - Phase 1 (Intake)</h2>
      <p style="font-size:12px;color:var(--muted);">
        Paste a NISCK ticket's description (and summary, if the live date is
        only there) to check parsing and the mandatory-field gate. Steps 2+
        aren't wired yet.
      </p>
      <div style="margin-bottom:10px;">
        <label style="display:block;font-size:12px;margin-bottom:4px;">Ticket key</label>
        <input type="text" id="nisc-ticket-key" placeholder="NISCK-82" style="width:200px;">
      </div>
      <div style="margin-bottom:10px;">
        <label style="display:block;font-size:12px;margin-bottom:4px;">Summary (optional)</label>
        <input type="text" id="nisc-summary" style="width:100%;">
      </div>
      <div style="margin-bottom:10px;">
        <label style="display:block;font-size:12px;margin-bottom:4px;">Description</label>
        <textarea id="nisc-description" rows="10" style="width:100%;font-family:var(--mono);"></textarea>
      </div>
      <button onclick="niscParseTicket()">Parse & check intake</button>
      <pre id="nisc-result" style="margin-top:14px;font-size:12px;white-space:pre-wrap;"></pre>
    </div>

c) ROLE_CONFIG. Find (around line 1824):

    admin:    { tabs: ['rerun','disagg','ratecomp','herrevoke','bctracker','bc','runbook','admin'], queueFilter: null },
    user:     { tabs: ['rerun','disagg','ratecomp','herrevoke','bctracker','bc','runbook','admin'], queueFilter: null },

Add 'nisc' to both arrays (not delivery's):

    admin:    { tabs: ['rerun','disagg','ratecomp','herrevoke','bctracker','bc','runbook','nisc','admin'], queueFilter: null },
    user:     { tabs: ['rerun','disagg','ratecomp','herrevoke','bctracker','bc','runbook','nisc','admin'], queueFilter: null },

d) New JS function. Add anywhere near switchTab() (e.g. right after it):

    async function niscParseTicket() {
      const key = document.getElementById('nisc-ticket-key').value.trim();
      const summary = document.getElementById('nisc-summary').value;
      const description = document.getElementById('nisc-description').value;
      const resultEl = document.getElementById('nisc-result');
      if (!key) { resultEl.textContent = 'Enter a ticket key first.'; return; }
      resultEl.textContent = 'Parsing...';
      try {
        const resp = await fetch(`/api/nisc/tickets/${encodeURIComponent(key)}/parse`, {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({description, summary}),
        });
        const data = await resp.json();
        resultEl.textContent = JSON.stringify(data, null, 2);
      } catch (e) {
        resultEl.textContent = 'Error: ' + e;
      }
    }

No switchTab() body change needed yet - there's nothing to lazy-load on
first open until Phase 2 adds a real tickets list.

## 5. Run the tests

    cd /Users/hemant/ps-automation/opshub
    export OPSHUB_LOCAL_NO_AUTH=1
    python -m pytest nisc_onboarding/tests/unit/ -v

test_scaffold.py's three tests stub out S3 (monkeypatched), so they run
with no AWS credentials needed. test_ticket_parser.py and test_intake.py
are unchanged from before.

## 6. See it in a browser

    python server.py

Open http://localhost:8080/ (or whatever port your server.py actually uses
- check its __main__ block if 8080 isn't right), click the new
"NISC Onboarding" tab, paste a real ticket's description, click "Parse &
check intake".

Paste back the pytest output, and separately let me know if the browser
check works or what breaks.
