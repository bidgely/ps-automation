"""Changes the NISC Onboarding nav-tab link from the old in-SPA debug
panel (switchTab('nisc')) to the new real full page at /nisc - same
pattern the app already uses for /login.

Run from ps-automation/opshub:
    python3 ui_drop/relink_nav_to_nisc_page.py
"""
import sys
from pathlib import Path

INDEX_PATH = Path("index.html")
BACKUP_PATH = Path("index.html.bak3")

if not INDEX_PATH.exists():
    print("ERROR: run this from ps-automation/opshub/")
    sys.exit(1)

content = INDEX_PATH.read_text()

OLD = '''<div class="nav-tab" data-tab="nisc" onclick="switchTab('nisc')">
    <span class="tab-icon">\u2b21</span> NISC Onboarding
  </div>'''
NEW = '''<div class="nav-tab" data-tab="nisc" onclick="window.location.href='/nisc'">
    <span class="tab-icon">\u2b21</span> NISC Onboarding
  </div>'''

if NEW in content:
    print("Already relinked - nothing to do.")
elif OLD not in content:
    print("WARNING: could not find the expected nav-tab block verbatim. "
          "Paste me `grep -n 'data-tab=\"nisc\"' index.html` and I'll fix this script.")
else:
    content = content.replace(OLD, NEW, 1)
    BACKUP_PATH.write_text(INDEX_PATH.read_text())
    INDEX_PATH.write_text(content)
    print(f"Nav tab relinked to /nisc. Backup saved to {BACKUP_PATH}.")
