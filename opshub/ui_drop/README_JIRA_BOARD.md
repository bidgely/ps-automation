# Real NISCK board on the home page

## What this adds
- `integrations/jira.py` - real Jira client, Basic Auth (email + API
  token - Atlassian's documented standard, confirmed correct, not a
  guess like the NA2 endpoints were).
- Confirmed real finding (pulled live 2026-11-29): only 7 NISCK tickets
  are currently active (not Phase 9/Done): NISCK-63, 86, 66, 74, 81, 73,
  83. Of those, only NISCK-63 (Sam Houston) and NISCK-86 (Kerrville PUB)
  are genuine new-member onboardings - the rest are AWB+EV add-on
  requests for already-onboarded members, which this tool's step catalog
  doesn't apply to. The home page now shows this distinction honestly
  rather than treating every board ticket as an onboarding run.
- Two new routes: GET /api/nisc/jira/active-tickets (the real board,
  merged with local parse state) and POST
  /api/nisc/jira/tickets/<key>/parse-from-jira (pulls the real
  description straight from Jira and runs it through intake - no more
  copy-pasting).
- Home page now shows the real board by default, with a "Parse from
  Jira" button per unparsed onboarding-looking ticket.

## You need to set two env vars for this to actually work live
Generate a Jira API token at:
https://id.atlassian.com/manage-profile/security/api-tokens

Then, wherever you run `python server.py` (add to your `.env` or export
directly):

    export NISC_JIRA_EMAIL=hemant@bidgely.com
    export NISC_JIRA_API_TOKEN=<the token you generated>

Without these, the home page still works - it shows an honest banner
("Could not load the real NISCK board: No Jira credentials configured...")
instead of crashing or silently showing nothing.

## Install
    cd /Users/hemant/ps-automation/opshub
    unzip -o ~/Downloads/nisc_onboarding_jira_board.zip -d .
    export NISC_JIRA_EMAIL=hemant@bidgely.com
    export NISC_JIRA_API_TOKEN=<your token>
    python -m pytest nisc_onboarding/tests/unit/ -v

Then restart `python server.py` and reload `/nisc` - the home page
should show the real 7 active tickets (or fewer/more, if the board's
changed since 2026-11-29).
