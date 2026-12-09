"""Applies the NISC Onboarding tab to index.html automatically, instead of
manual copy-paste. Run this from the ps-automation/opshub directory:

    python3 apply_index_html_patch.py

Makes a .bak copy first. Safe to re-run (checks for already-applied
markers and skips them rather than double-inserting).
"""
import re
import sys
from pathlib import Path

INDEX_PATH = Path("index.html")
BACKUP_PATH = Path("index.html.bak")

if not INDEX_PATH.exists():
    print("ERROR: index.html not found in current directory. "
          "Run this from ps-automation/opshub/")
    sys.exit(1)

content = INDEX_PATH.read_text()

if 'data-tab="nisc"' in content:
    print("Nav tab already present - skipping nav-tab insertion.")
else:
    RUNBOOK_NAV_ANCHOR = (
        '<div class="nav-tab" data-tab="runbook" onclick="switchTab(\'runbook\')">\n'
        '    <span class="tab-icon">\u2726</span> Runbook Creation\n'
        '  </div>'
    )
    NISC_NAV_TAB = (
        RUNBOOK_NAV_ANCHOR + '\n'
        '  <div class="nav-tab" data-tab="nisc" onclick="switchTab(\'nisc\')">\n'
        '    <span class="tab-icon">\u2b21</span> NISC Onboarding\n'
        '  </div>'
    )
    if RUNBOOK_NAV_ANCHOR not in content:
        print("WARNING: could not find the expected Runbook Creation nav-tab "
              "block verbatim - nav tab NOT inserted. Paste me what "
              "`grep -n 'data-tab=\"runbook\"' index.html` shows and I'll fix this script.")
    else:
        content = content.replace(RUNBOOK_NAV_ANCHOR, NISC_NAV_TAB, 1)
        print("Nav tab inserted.")

if 'id="page-nisc"' in content:
    print("Page panel already present - skipping page-panel insertion.")
else:
    panel_html = Path("ui_drop/nisc_panel.html").read_text()
    # Strip the two leading HTML comment blocks (instructions only, not markup)
    panel_html = re.sub(r'<!--.*?-->\s*', '', panel_html, flags=re.DOTALL, count=2)
    if "</body>" not in content:
        print("WARNING: no </body> tag found - page panel NOT inserted. "
              "Paste me the last 20 lines of index.html and I'll fix this script.")
    else:
        content = content.replace("</body>", panel_html + "\n</body>", 1)
        print("Page panel inserted (right before </body>).")

ROLE_CONFIG_ANCHOR = (
    "tabs: ['rerun','disagg','ratecomp','herrevoke','bctracker','bc','runbook','admin']"
)
NISC_ROLE_CONFIG = (
    "tabs: ['rerun','disagg','ratecomp','herrevoke','bctracker','bc','runbook','nisc','admin']"
)
if NISC_ROLE_CONFIG in content:
    print("ROLE_CONFIG already includes 'nisc' - skipping.")
else:
    count = content.count(ROLE_CONFIG_ANCHOR)
    if count == 0:
        print("WARNING: could not find the expected ROLE_CONFIG tabs array verbatim - "
              "NOT modified. Paste me what `grep -n \"tabs: \\['rerun\" index.html` "
              "shows and I'll fix this script.")
    else:
        content = content.replace(ROLE_CONFIG_ANCHOR, NISC_ROLE_CONFIG)
        print(f"ROLE_CONFIG updated ({count} occurrence(s) - should be 2, for admin and user).")

if "niscFetchJSON" in content:
    print("JS functions already present - skipping JS insertion.")
else:
    JS_ANCHOR = "// \u2500\u2500\u2500 SHARED BATCH HELPER \u2500\u2500\u2500"
    if JS_ANCHOR not in content:
        print("WARNING: could not find the expected switchTab()/SHARED BATCH HELPER "
              "anchor verbatim - JS NOT inserted. Paste me what "
              "`grep -n 'function switchTab\\|SHARED BATCH HELPER' index.html` "
              "shows and I'll fix this script.")
    else:
        panel_js = Path("ui_drop/nisc_panel.js").read_text()
        # Strip the leading comment block (instructions only)
        panel_js = re.sub(r'^//.*\n(//.*\n)*\n', '', panel_js)
        content = content.replace(JS_ANCHOR, panel_js + "\n" + JS_ANCHOR, 1)
        print("JS functions inserted.")

BACKUP_PATH.write_text(INDEX_PATH.read_text())
INDEX_PATH.write_text(content)
print(f"\nDone. Original backed up to {BACKUP_PATH}. Restart server.py and reload the page.")
