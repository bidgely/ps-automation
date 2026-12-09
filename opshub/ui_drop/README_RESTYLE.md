# Restyle the NISC panel to match Ops Hub's real theme

The first version used guessed inline styles instead of the app's actual
classes, so inputs rendered as plain white browser-default boxes. This
fixes it using the real classes confirmed from your index.html:
form-label, form-input, form-textarea, card / card-title, btn btn-primary,
btn btn-outline btn-sm.

## Run it

    cd /Users/hemant/ps-automation/opshub
    unzip -o ~/Downloads/nisc_onboarding_panel_restyle.zip -d .
    python3 ui_drop/reapply_nisc_panel.py

This only replaces the panel's HTML (the inputs/buttons/cards) - it does
NOT touch the nav tab, ROLE_CONFIG, or JS functions you already have from
the earlier patch, since those were never the problem.

## After it runs

    python server.py

Restart (Flask won't hot-reload), reload http://localhost:8080/, click
NISC Onboarding - inputs and buttons should now look like every other
tab's dark-themed fields, not plain white boxes.
