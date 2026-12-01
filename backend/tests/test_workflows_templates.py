"""Every library template must be a valid workflow apart from the people/IDs the user picks."""
import re

import grc.modules.workflows  # noqa: F401  (loads the library + hooks)
from grc.modules.workflows import engine
from grc.modules.workflows.actions import ACTIONS
from grc.modules.workflows.templates import TEMPLATES
from grc.modules.workflows.triggers import EVENT_NAMES

SETUP_FIELDS = {"Users", "Approvers", "Connection ID", "Connector ID", "Teams connection ID", "Channel ID",
                "Campaign ID", "Credential profile ID", "Source key", "Report schedule ID",
                "Owner", "Configuration item ID", "KB article ID",
                "Slack connection ID", "Ticketing connection ID"}


def _setup_only(err: str) -> bool:
    m = re.search(r"'([^']+)' is required", err)
    return (bool(m and m.group(1) in SETUP_FIELDS) or "pick at least one approver" in err
            or "pick the workflow to run" in err)


def test_template_keys_unique_and_many():
    keys = [t["key"] for t in TEMPLATES]
    assert len(keys) == len(set(keys))
    names = [t["name"].lower() for t in TEMPLATES]
    assert len(names) == len(set(names)), sorted({n for n in names if names.count(n) > 1})
    assert len(keys) >= 60


def test_every_template_is_valid_except_setup():
    for t in TEMPLATES:
        errs = [e for e in engine.validate(t) if not _setup_only(e)]
        assert errs == [], (t["key"], errs)
        if t["trigger_type"] == "event":
            assert t["trigger_event"] in EVENT_NAMES, t["key"]
        for n in t["graph"]["nodes"]:
            if n["type"] == "action":
                assert n["config"]["action"] in ACTIONS, (t["key"], n["config"]["action"])
            assert "position" in n, t["key"]


def test_setup_notes_cover_missing_people():
    for t in TEMPLATES:
        if any(_setup_only(e) for e in engine.validate(t)):
            assert t["setup"], f"{t['key']} needs setup notes"


def test_pentest_template_is_gated():
    bad = {"trigger_type": "manual", "graph": {"nodes": [
        {"id": "trigger", "type": "trigger", "config": {}},
        {"id": "p", "type": "action", "label": "pt", "config": {"action": "pentest.start_run", "params": {"asset_ids": "1"}}}],
        "edges": [{"source": "trigger", "target": "p", "label": ""}]}}
    assert any("must come after an Approval" in e for e in engine.validate(bad))


def test_every_trigger_has_a_template():
    used = {t["trigger_event"] for t in TEMPLATES if t["trigger_type"] == "event"}
    missing = sorted(EVENT_NAMES - used)
    assert missing == [], missing
