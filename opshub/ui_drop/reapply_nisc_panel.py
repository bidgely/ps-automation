"""Replaces the already-inserted NISC panel (plain, unstyled inputs) with
the corrected version using the app's real form-input/card/btn classes.
Run from ps-automation/opshub:

    python3 ui_drop/reapply_nisc_panel.py

Only touches the <div class="page" id="page-nisc">...</div> block,
immediately before </body>. Leaves the nav tab, ROLE_CONFIG, and JS
functions alone (unchanged, already correct).
"""
import sys
from pathlib import Path

INDEX_PATH = Path("index.html")
BACKUP_PATH = Path("index.html.bak2")

if not INDEX_PATH.exists():
    print("ERROR: index.html not found in current directory. "
          "Run this from ps-automation/opshub/")
    sys.exit(1)

content = INDEX_PATH.read_text()

START_MARKER = '<div class="page" id="page-nisc">'
if START_MARKER not in content:
    print("ERROR: could not find the existing NISC panel "
          '(<div class="page" id="page-nisc">) - nothing to replace. '
          "If the panel was never inserted, use apply_index_html_patch.py instead.")
    sys.exit(1)

start_idx = content.index(START_MARKER)
end_idx = content.index("</body>", start_idx)
if end_idx == -1:
    print("ERROR: found the panel start but no </body> after it - aborting, nothing changed.")
    sys.exit(1)

new_panel_html = Path("ui_drop/nisc_panel.html").read_text()
# Strip the two leading HTML comment blocks (instructions only, not markup)
import re
new_panel_html = re.sub(r'<!--.*?-->\s*', '', new_panel_html, flags=re.DOTALL, count=2)

new_content = content[:start_idx] + new_panel_html + "\n" + content[end_idx:]

BACKUP_PATH.write_text(content)
INDEX_PATH.write_text(new_content)
print(f"Panel replaced. Previous version backed up to {BACKUP_PATH}.")
print("Restart server.py and reload the page.")
