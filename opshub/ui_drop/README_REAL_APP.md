# The real NISC Onboarding app (not the mockup, not the debug panel)

This replaces both earlier UI attempts with a proper page, built from
the NISC_Onboarding_Mockup.html design but with NO simulation - every
number and status comes from a real fetch() to /api/nisc/*.

Steps 1-4 have real, working actions (parse, create-cluster, map-cluster,
config diff). Steps 5-16 show their real target description but are
honestly marked "Not built yet" - there's no orchestrator, run store, or
step engine behind them.

## 1. Unzip
    cd /Users/hemant/ps-automation/opshub
    unzip -o ~/Downloads/nisc_onboarding_real_app.zip -d .

This adds nisc_onboarding/static/nisc_app.html and replaces
nisc_onboarding/routes.py (adds the GET /nisc route - everything else
in routes.py is unchanged).

## 2. Relink the nav tab to the new page
    python3 ui_drop/relink_nav_to_nisc_page.py

This changes the "NISC Onboarding" nav tab to navigate to the new /nisc
page (its own full page, own light theme matching the mockup) instead
of switching to the small dark-themed debug panel from before. The old
panel's markup is left in index.html, unused - harmless, but tell me if
you'd rather I give you a script to remove it too.

## 3. Run the tests
    source .venv/bin/activate
    export OPSHUB_LOCAL_NO_AUTH=1
    python -m pytest nisc_onboarding/tests/unit/ -v

## 4. Try it
    python server.py
(Restart if already running.) Click "NISC Onboarding" in the nav - it
should now navigate to a full page at http://localhost:8080/nisc with
the mockup's visual design: NA2 token box, "parse a new ticket" box, a
ticket list, and - once you open a ticket - the 16-step nav with real
status and real actions for steps 1-4.

Try it against NISCK-82: open it from the list (or re-parse it if it's
not there), click through to step 2 and hit "Create Cluster" (dry-run
checked) - should show status: exists against Wellsboro's real cluster,
same as the curl tests did.
