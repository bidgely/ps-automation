# Apply the NISC tab to index.html - automated

This was always meant to be a manual edit, but given it's been missed
through several rounds, here's a script that does it for you.

## Run it

    cd /Users/hemant/ps-automation/opshub
    unzip -o ~/Downloads/nisc_onboarding_index_html_patch.zip -d .
    python3 ui_drop/apply_index_html_patch.py

It makes an `index.html.bak` backup first, then edits `index.html` in
place: adds the nav tab, the page panel, updates ROLE_CONFIG for admin
and user (not delivery), and adds all the JS functions. It's safe to
run twice - it detects what's already there and skips it.

## If it prints a WARNING instead of inserting something

That means your index.html doesn't match the exact text this script
expects at that spot (maybe it's changed since we last looked). Run
whichever grep command the warning message tells you to, paste the
output back, and I'll fix the script's anchor text.

## After it runs

    python server.py

(Restart it if it's already running - Flask doesn't pick up index.html
changes live.) Open http://localhost:8080/, and you should now see a
"NISC Onboarding" tab in the nav bar, between "Runbook Creation" and
"Run History".

## If something looks wrong in the browser

Compare `index.html` against `index.html.bak` to see exactly what changed:

    diff index.html.bak index.html

If you want to undo it entirely:

    cp index.html.bak index.html
