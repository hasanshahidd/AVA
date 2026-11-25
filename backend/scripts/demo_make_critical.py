"""Mentor demo helper: make DEMO finding #18 critical (fires vulnerability.severity_changed),
or put it back with --reset.

    .venv/Scripts/python scripts/demo_make_critical.py          # trigger
    .venv/Scripts/python scripts/demo_make_critical.py --reset  # back to medium, no owner
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(pathlib.Path(__file__).resolve().parents[1] / ".env")
import grc.modules.workflows  # noqa: E402,F401  (installs the event hooks)
from grc.db import open_tenant_session  # noqa: E402
from grc.models import Vulnerability  # noqa: E402

db = open_tenant_session("example")
v = db.get(Vulnerability, 18)
if "--reset" in sys.argv:
    v.severity, v.assigned_to = "medium", None
    print("Finding #18 reset: severity medium, no owner.")
else:
    v.severity = "critical"
    print("Finding #18 is now CRITICAL - the workflow starts within a few seconds.")
db.commit()
