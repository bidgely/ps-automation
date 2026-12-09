# NISC Onboarding — Orchestrator (run state machine for steps 1-4)

This adds a real run engine that drives steps 1-4 (Intake, Create Cluster,
Map Cluster, Cluster Config Diff) with state tracking, retries, a human
approval gate before any real write to NA2, and a global kill switch. Steps
5-16 are untouched — they still have no agent or run logic, by design (they
need S3/Trino/SQS access this tool doesn't have confirmed yet).

## 0. One-time cleanup (found while rebuilding this — do this first)

Phase 1's very first drop created `nisc_onboarding/store/` (an
ETag-conditional S3 store design) before Phase 1b replaced it with the
flatter `nisc_onboarding/store.py` you've been using ever since. The
Phase 1b README told you to `rm -rf store templates` at the time — if that
old `store/` folder is still sitting in your checkout alongside the current
`store.py`, delete it now:

    cd /Users/hemant/ps-automation/opshub/nisc_onboarding
    rm -rf store

(If you already deleted it back when Phase 1b shipped, there's nothing to
do here — just confirming it's gone, since `nisc_onboarding/store.py` and a
`nisc_onboarding/store/` directory existing side by side is exactly the kind
of thing that causes confusing import bugs later.)

## 1. Unzip — overwrites store.py, routes.py, static/nisc_app.html; adds
   core/orchestrator.py and three test files

    cd /Users/hemant/ps-automation/opshub
    unzip -o ~/Downloads/nisc_onboarding_orchestrator.zip -d .

No changes to `server.py` or `index.html` needed — this only touches files
inside `nisc_onboarding/`.

## 2. Run the tests

    cd /Users/hemant/ps-automation/opshub
    source venv/bin/activate   # however you normally activate it
    OPSHUB_LOCAL_NO_AUTH=1 python -m pytest nisc_onboarding/tests -q

Expect `58 passed` (49 existing/fixed + 9 new orchestrator unit tests). One
pre-existing test (`test_parse_ticket_then_appears_in_list`) is fixed in
this drop too — it was failing because the parse route now calls NA2 for a
duplicate check and the test fixture didn't mock the token lookup. Fixed by
mocking `store.get_post_token` in the fixture; not related to the
orchestrator itself.

## 3. Restart the server and try it

    # kill whatever's on :8080, then:
    OPSHUB_LOCAL_NO_AUTH=1 python server.py

Open `/nisc`, parse a ticket (or open one you'd already parsed before) — its
page now shows an "Automated run · steps 1-4" card above the manual step
nav. Click **Advance** to run the next step. Writes (Create Cluster, Map
Cluster) always try dry-run first and then hold with the dry-run result
shown, waiting for **Approve & run for real** — which asks for your name and
only then calls NA2 for real. The manual per-step buttons you already had
still work exactly as before; the orchestrator is a parallel path on the
same ticket, not a replacement.

The home page also has a real **Freeze all runs (kill switch)** button now —
toggling it on makes every ticket's Advance button refuse to run anything
(it still shows the UI, but `blocked_reason` says the kill switch is active)
until someone turns it back off. This is a true global switch, backed by
one S3 object (`kill_switch.json`), independent of any single ticket's run.

## What's real here vs. what still isn't

- **Real**: step ordering, retry counting (3 attempts before a step needs a
  manual `reset`), the dry-run-then-approve gate for both write steps, the
  kill switch, and a `runs.json` record per ticket you can inspect directly
  in S3 if you want to see the raw state.
- **Still not built**: nothing here adds new NA2/Jira confirmations — it
  only orchestrates the same `DataServerClient`/`JiraClient` calls that
  already existed. Step 3's known open question (is re-running `map_cluster`
  against an already-mapped utility safe?) is NOT resolved by this — the
  orchestrator just surfaces the `precheck_skipped` warning more visibly
  when it holds for approval, so whoever approves sees it. SLA/time-based
  tracking is still not built (there's no "this step has been held for 2
  days" alert) — only status, not elapsed-time thresholds.
