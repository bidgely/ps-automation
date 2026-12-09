# NISC Onboarding - UI (Phase 1+2 wrap-up) + read-only cluster-configs

## 1. Unzip the backend update
    cd /Users/hemant/ps-automation/opshub
    unzip -o ~/Downloads/nisc_onboarding_ui_and_configs_read.zip -d .

This replaces nisc_onboarding/routes.py (adds two new read-only routes:
GET /api/nisc/tickets/<key>/cluster-configs and
GET /api/nisc/cluster-configs/<cluster_id>) - nothing else changes.

## 2. index.html edits (same 4 spots as the Phase 1 README, now with more content)

a) Nav tab - find the "runbook" nav-tab block (~line 528) and add right after it:
   see nisc_panel.html's first comment block for the exact tag to add.

b) Page panel - add nisc_panel.html's <div class="page" id="page-nisc">...</div>
   block anywhere alongside the other page divs.

c) ROLE_CONFIG (~line 1824) - make sure 'nisc' is in both admin's and user's
   tabs arrays (not delivery's) - if you did this during Phase 1, it's
   already there; nothing new needed here.

d) JS functions - add everything in nisc_panel.js anywhere near switchTab().

## 3. Run the tests
    source .venv/bin/activate
    export OPSHUB_LOCAL_NO_AUTH=1
    python -m pytest nisc_onboarding/tests/unit/ -v

## 4. Try it in the browser
    python server.py
Open http://localhost:8080/, click "NISC Onboarding", and:
  - Save your NA2 token
  - Paste NISCK-82's real ticket text, Parse & check intake
  - Create Cluster (dry run checked) - should show "status": "exists"
  - Fetch configs by clusterId: paste 7bc6c270-cc66-11f1-93f5-3b6a92d40fc6
    (Wellsboro's real, confirmed clusterId) and click "Fetch by clusterId"

That last step is the important one right now: whatever real JSON comes
back is exactly what's needed to build Step 4's actual config-WRITE logic
correctly instead of guessing field names. Paste that response back here
once you see it.
