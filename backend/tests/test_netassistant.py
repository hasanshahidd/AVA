"""Network assistant: rule-based routing + answers (no AI), write actions only on confirm with the user's
permission + audit, the AI tool-calling loop with the provider, guardrail and allow-list paths mocked."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from grc.modules.netmon import alarms
from grc.modules.netsvc import assistant
from tests.pg_scratch import scratch_session


def _setup(db, monkeypatch):
    from grc.models import GRCUser, ITAsset, NetFlowBucket, NetService, Tenant
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    monkeypatch.setattr(assistant, "_tids", lambda db, user: [1])
    db.add_all([Tenant(id=1, name="t1", slug="t1", primary_contact_email="boss@t1.test"), Tenant(id=2, name="t2", slug="t2")])
    db.flush()
    a = {}
    for tid, name, ip in ((1, "core-sw-01", "10.0.0.1"), (1, "access-sw-03", "10.0.0.3"), (1, "srv-db-01", "10.0.0.10"),
                          (1, "fin-pc-01", "10.0.0.50"), (1, "mail-01", "10.0.0.5"), (2, "access-sw-03-t2", "10.9.0.3")):
        x = ITAsset(tenant_id=tid, name=name, asset_type="infrastructure", status="active", ip_address=ip)
        db.add(x)
        db.flush()
        a[name] = x
    cause = alarms.raise_alarm(db, 1, "down:core", kind="unreachable", source="poll", severity="critical",
                               title="core-sw-01 is not answering", asset_id=a["core-sw-01"].id)
    sym = alarms.raise_alarm(db, 1, "down:acc", kind="unreachable", source="poll", severity="critical",
                             title="access-sw-03 is not answering", asset_id=a["access-sw-03"].id)
    sym.root_cause_id = cause.id
    alarms.raise_alarm(db, 2, "down:t2", kind="unreachable", source="poll", severity="critical", title="t2 secret down",
                       asset_id=a["access-sw-03-t2"].id)
    now = datetime.utcnow().replace(second=0, microsecond=0)
    db.add_all([NetFlowBucket(tenant_id=1, ts=now - timedelta(hours=1), src_ip="10.0.0.50", dst_ip="8.8.8.8", protocol=6,
                              app_port=443, bytes=3.2e9, packets=1e6, flows=10),
                NetFlowBucket(tenant_id=1, ts=now - timedelta(hours=2), src_ip="10.0.0.10", dst_ip="1.1.1.1", protocol=6,
                              app_port=443, bytes=1.1e9, packets=1e5, flows=3),
                NetFlowBucket(tenant_id=2, ts=now - timedelta(hours=1), src_ip="10.9.0.3", dst_ip="8.8.8.8", protocol=6,
                              app_port=443, bytes=9e12, packets=1, flows=1),
                NetService(tenant_id=1, name="Email", asset_ids=[a["mail-01"].id], sla_target=99.9)])
    viewer = GRCUser(username="viewer", email="viewer@t1.test", is_active=True)
    boss = GRCUser(username="boss", email="boss@t1.test", is_active=True)
    db.add_all([viewer, boss])
    db.commit()
    return a, cause, sym, viewer, boss


def test_rule_based_answers_without_ai(monkeypatch):
    monkeypatch.setattr(assistant, "ai_configured", lambda db, tid: False)
    with scratch_session(full_schema=True) as db:
        a, cause, sym, viewer, _ = _setup(db, monkeypatch)
        r = assistant.ask(db, viewer, "What is wrong on the network?")
        assert not r["ai"] and r["note"] == assistant.OFF_NOTE and r["used"] == ["list_active_alarms"]
        assert "1 active network problem (1 critical)" in r["answer"] and "core-sw-01 is not answering" in r["answer"]
        assert "1 more alarm is only a symptom" in r["answer"] and "t2 secret" not in r["answer"]
        assert r["links"][0]["href"].endswith(f"nv=alarms&alarm={cause.id}")
        assert r["actions"] == [{"tool": "acknowledge_alarm", "args": {"alarm_id": cause.id}, "label": "Acknowledge “core-sw-01 is not answering”",
                                 "confirm": r["actions"][0]["confirm"]}]

        r = assistant.ask(db, viewer, "Why is access-sw-03 down?")
        assert r["used"] == ["device_status"] and r["answer"].startswith("access-sw-03 is not answering")
        assert "Most likely cause: core-sw-01 is not answering" in r["answer"]
        assert any(l["href"].endswith(f"alarm={cause.id}") for l in r["links"])
        assert {x["tool"] for x in r["actions"]} == {"acknowledge_alarm", "create_ticket", "open_maintenance"}

        r = assistant.ask(db, viewer, "Who uses the most internet today?")
        assert r["used"] == ["top_talkers"] and "1. fin-pc-01 (10.0.0.50): 3.2 GB" in r["answer"]
        assert "2. srv-db-01" in r["answer"] and "TB" not in r["answer"]                     # tenant 2 not counted
        assert r["links"][0]["href"].endswith("nv=traffic")

        r = assistant.ask(db, viewer, "Is the Email service OK this week?")
        assert r["used"] == ["service_availability"] and r["answer"].startswith("Email is up right now; available 100.00% over the last 7 days")

        r = assistant.ask(db, viewer, "How does traffic get from srv-db-01 to fin-pc-01?")
        assert r["used"] == ["path_trace"] and "srv-db-01" in r["answer"]
        assert any("nv=trace" in l["href"] and "from=srv-db-01" in l["href"] and "to=fin-pc-01" in l["href"] for l in r["links"])

        r = assistant.ask(db, viewer, "tell me a joke")
        assert r["answer"].startswith("I can answer questions like") and not r["used"]
        assert assistant.mentioned_devices(db, [1], "is 10.0.0.1 ok") == [(a["core-sw-01"].id, "core-sw-01", "10.0.0.1")]
        assert assistant.mentioned_devices(db, [1], "access-sw-03-t2") == []                  # another tenant's device


def test_write_actions_need_confirm_permission_and_audit(monkeypatch):
    from grc.models import AuditLog
    with scratch_session(full_schema=True) as db:
        a, cause, _, viewer, boss = _setup(db, monkeypatch)
        with pytest.raises(HTTPException) as e:
            assistant.r_act(assistant.ActIn(tool="acknowledge_alarm", args={"alarm_id": cause.id}), db, viewer)
        assert e.value.status_code == 403 and cause.state == "open"
        out = assistant.r_act(assistant.ActIn(tool="acknowledge_alarm", args={"alarm_id": cause.id}), db, boss)
        assert out["ok"] and out["message"] == "Alarm acknowledged." and cause.state == "acknowledged"
        with pytest.raises(HTTPException) as e:
            assistant.r_act(assistant.ActIn(tool="open_maintenance", args={"name": "x", "hours": 2, "nope": 1}), db, boss)
        assert e.value.status_code == 422
        with pytest.raises(Exception):
            assistant.ActIn(tool="delete_everything", args={})
        assert [(x.action, x.user_id) for x in db.query(AuditLog).all()] == [("mcp:acknowledge_alarm", boss.id)]


class _Client:
    def __init__(self, script):
        self.script, self.seen = list(script), []
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **kw):
        self.seen.append({**kw, "messages": list(kw["messages"])})   # the caller keeps appending to its list
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def _tool_call(name, args, i="c1"):
    return NS(choices=[NS(message=NS(content=None, tool_calls=[NS(id=i, function=NS(name=name, arguments=json.dumps(args)))]))])


def _final(text):
    return NS(choices=[NS(message=NS(content=text, tool_calls=None))])


def _ai(monkeypatch, client):
    from grc.modules.helpdesk_native.rca.ai import client as ai_client
    monkeypatch.setattr(assistant, "ai_configured", lambda db, tid: True)
    monkeypatch.setattr(ai_client, "for_tenant", lambda *a, **k: NS(client=client, model="m"))


def test_ai_tool_loop_links_and_proposals(monkeypatch):
    with scratch_session(full_schema=True) as db:
        a, cause, sym, viewer, _ = _setup(db, monkeypatch)
        c = _Client([_tool_call("find_device", {"name": "access-sw"}),
                     _tool_call("device_status", {"asset_id": a["access-sw-03"].id}, "c2"),
                     _tool_call("acknowledge_alarm", {"alarm_id": sym.id}, "c3"),
                     _final("access-sw-03 is down because core-sw-01 is not answering.\nPress Confirm to acknowledge.")])
        _ai(monkeypatch, c)
        r = assistant.ask(db, viewer, "Why is access-sw-03 down?")
        assert r["ai"] and r["note"] is None and r["used"] == ["find_device", "device_status"]
        assert r["answer"].startswith("access-sw-03 is down because core-sw-01")
        assert r["actions"][0]["tool"] == "acknowledge_alarm" and sym.state == "open"         # proposed, never run
        assert any(l["href"].endswith(f"alarm={sym.id}") for l in r["links"])
        tools = {t["function"]["name"] for t in c.seen[0]["tools"]}
        assert {"device_status", "find_device", "acknowledge_alarm"} <= tools
        found = json.loads(c.seen[1]["messages"][-1]["content"])["items"]
        assert [x["name"] for x in found] == ["access-sw-03"]                                  # tenant 2's twin not found
        # another tenant's device through the AI: the tool refuses
        c2 = _Client([_tool_call("device_status", {"asset_id": a["access-sw-03-t2"].id}), _final("Not found.")])
        _ai(monkeypatch, c2)
        assistant.ask(db, viewer, "status of device")
        assert "not found" in json.loads(c2.seen[1]["messages"][-1]["content"])["error"].lower()


def test_ai_guardrail_allowlist_and_failure_fall_back(monkeypatch):
    from grc.ai_gateway import gateway
    with scratch_session(full_schema=True) as db:
        _, cause, _, viewer, _ = _setup(db, monkeypatch)
        _ai(monkeypatch, _Client([gateway.GuardrailBlocked("audit", "Limit reached: AI calls today 100 of 100")]))
        r = assistant.ask(db, viewer, "What is wrong on the network?")
        assert not r["ai"] and "guardrails stopped" in r["note"] and "Limit reached" in r["note"]
        assert "core-sw-01 is not answering" in r["answer"]                                     # still answered from data
        _ai(monkeypatch, _Client([RuntimeError("provider said: secret prompt text")]))
        r = assistant.ask(db, viewer, "What is wrong on the network?")
        assert "did not answer" in r["note"] and "secret" not in json.dumps(r)
        monkeypatch.setattr(gateway, "last_result", lambda: {"hits": [{"guardrail": "tool_allowlist", "action": "redacted"}]})
        _ai(monkeypatch, _Client([_final("I can't see the network.")]))
        r = assistant.ask(db, viewer, "What is wrong on the network?")
        assert "Allowed AI tools" in r["note"] and "core-sw-01" in r["answer"]
