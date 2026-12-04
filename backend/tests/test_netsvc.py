"""Enterprise network monitoring: SLA availability maths, service reports + SLA alarms, branch collector ingest
(auth, tenant / site isolation, poller skip) and the network MCP tools' permissions."""
import base64
import json
from datetime import datetime, timedelta

import pytest

from grc.modules.netmon import alarms, parse
from grc.modules.netsvc import mcp, sites, sla
from tests.pg_scratch import scratch_session

T0 = datetime(2026, 12, 1, 0, 0)
H = timedelta(hours=1)


def test_availability_overlaps_and_maintenance():
    # two members down at overlapping times: 02:00-04:00 and 03:00-05:00 = 3 h down, counted once
    a = sla.availability([(T0 + 2 * H, T0 + 4 * H), (T0 + 3 * H, T0 + 5 * H)], [], T0, T0 + 24 * H)
    assert a["down_seconds"] == 3 * 3600 and a["pct"] == round(100 * (1 - 3 / 24), 4) and a["outages"] == 1
    # maintenance 04:00-06:00 removes 1 h of the outage and 2 h from the measured time
    m = sla.availability([(T0 + 2 * H, T0 + 4 * H), (T0 + 3 * H, T0 + 5 * H)], [(T0 + 4 * H, T0 + 6 * H)], T0, T0 + 24 * H)
    assert m["down_seconds"] == 2 * 3600 and m["counted_seconds"] == 22 * 3600 and m["pct"] == round(100 * (1 - 2 / 22), 4)
    # outages outside the window are clipped; a window fully in maintenance is 100 %
    assert sla.availability([(T0 - 5 * H, T0 + H)], [], T0, T0 + 4 * H)["pct"] == 75.0
    assert sla.availability([(T0, T0 + H)], [(T0 - H, T0 + 5 * H)], T0, T0 + 4 * H)["pct"] == 100.0
    assert sla.subtract([(T0, T0 + 4 * H)], [(T0 + H, T0 + 2 * H)]) == [(T0, T0 + H), (T0 + 2 * H, T0 + 4 * H)]


def _setup(db):
    from grc.models import ITAsset, Tenant
    db.add_all([Tenant(id=1, name="t1", slug="t1", primary_contact_email="boss@t1.test"), Tenant(id=2, name="t2", slug="t2")])
    db.flush()
    out = {}
    for tid, name, ip in ((1, "mail-01", "10.0.0.5"), (1, "dc-01", "10.0.0.6"), (1, "br-sw-01", "10.20.0.2"),
                          (1, "br-fw-01", "10.20.0.1"), (1, "hq-sw-01", "10.0.0.2"), (2, "other-sw", "10.20.0.3")):
        a = ITAsset(tenant_id=tid, name=name, asset_type="infrastructure", status="active", ip_address=ip)
        db.add(a)
        db.flush()
        out[name] = a
    return out


def test_service_report_and_sla_alarm(monkeypatch):
    from grc.models import NetAlarm, NetMaintenance, NetService
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    with scratch_session(full_schema=True) as db:
        a = _setup(db)
        svc = NetService(tenant_id=1, name="Email", asset_ids=[a["mail-01"].id, a["dc-01"].id], sla_target=99.0)
        db.add(svc)
        now = T0 + 10 * 24 * H
        mk = lambda key, asset, kind, s, e, **d: db.add(NetAlarm(  # noqa: E731
            tenant_id=1, key=key, kind=kind, source="poll", severity="critical", title=key, asset_id=asset.id, detail=d,
            state="resolved" if e else "open", first_seen=s, last_seen=e or now, resolved_at=e, comments=[]))
        mk("down:mail", a["mail-01"], "unreachable", now - 6 * H, now - 3 * H)
        mk("down:dc", a["dc-01"], "unreachable", now - 4 * H, now - 2 * H)                 # overlaps mail-01
        mk("link:dc:access", a["dc-01"], "link_down", now - 20 * H, now - 19 * H)          # access port: not counted
        mk("link:dc:uplink", a["dc-01"], "link_down", now - 30 * H, now - 29 * H, uplink=True)
        mk("down:other", a["hq-sw-01"], "unreachable", now - 9 * H, None)                  # not a member
        db.add(NetMaintenance(tenant_id=1, name="patching", asset_ids=[a["mail-01"].id], starts_at=now - 6 * H, ends_at=now - 5 * H))
        db.add(NetMaintenance(tenant_id=1, name="other site", asset_ids=[a["hq-sw-01"].id], starts_at=now - 3 * H, ends_at=now - 2 * H))
        db.commit()
        r = sla.report(db, svc, now)
        assert r["day"]["down_seconds"] == 3 * 3600 and r["day"]["counted_seconds"] == 23 * 3600     # 5h..2h ago minus maintenance
        assert r["week"]["down_seconds"] == 4 * 3600 and r["status"] == "at_risk" and r["down_now"] == []
        assert len(r["daily"]) == 30 and r["daily"][-1]["date"] == now.date().isoformat()
        assert sla.evaluate(db, 1, now) == {"breached": 0}
        svc.sla_target = 99.95
        db.commit()
        assert sla.evaluate(db, 1, now) == {"breached": 1}
        al = db.query(NetAlarm).filter(NetAlarm.key == f"sla:s{svc.id}").one()
        assert al.kind == "sla" and al.state == "open" and "Email" in al.title
        svc.sla_target = 99.0
        db.commit()
        sla.evaluate(db, 1, now)
        assert al.state == "resolved"


class _Agent:
    def __init__(self, id_, tenant_id):
        self.id, self.tenant_id = id_, tenant_id


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def test_collector_ingest_isolation_and_poller_skip(monkeypatch):
    import struct
    import socket
    from grc.models import IntegrationConnection, NetAlarm, NetFlowBucket, NetIfSample, NetSite
    from grc.modules.netmon import poller
    from grc.modules.netsvc import router
    from tests.test_netmon import FakeSwitch
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    with scratch_session(full_schema=True) as db:
        a = _setup(db)
        site = NetSite(tenant_id=1, name="Branch Lahore", collector_agent_id=50, subnets=["10.20.0.0/24"], asset_ids=[])
        db.add(site)
        conn = IntegrationConnection(tenant_id=1, connection_name="br-sw-01", integration_type="snmp_v2c", category="network",
                                     console_url="10.20.0.2", is_active=True)
        hq = IntegrationConnection(tenant_id=1, connection_name="hq-sw-01", integration_type="snmp_v2c", category="network",
                                   console_url="10.0.0.2", is_active=True)
        db.add_all([conn, hq])
        db.commit()
        assert sites.members(db, 1, [site])[site.id] == {a["br-sw-01"].id, a["br-fw-01"].id}   # tenant 2's 10.20.0.3 excluded

        # the central poller leaves the branch switch to its collector
        from grc.modules.compliance_plugins.services import credentials
        monkeypatch.setattr(credentials, "resolve_credentials_for_connection", lambda c: {})
        assert sites.remote_connection_ids(db, 1, [conn, hq]) == {conn.id}

        flow = struct.pack("!HHIIIIBBH", 5, 1, 0, 0, 0, 0, 0, 0, 0) + struct.pack(
            "!4s4s4sHHIIIIHHBBBBHHBBH", socket.inet_aton("10.20.0.50"), socket.inet_aton("8.8.8.8"), b"\0" * 4, 1, 2, 5, 5000,
            0, 0, 50000, 443, 0, 0, 6, 0, 0, 0, 0, 0, 0)
        down = b"<187>%LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down"
        fake = FakeSwitch()
        walk = {base: fake.walk(base) for base in poller.COLS.values()}
        batch = {"datagrams": [{"kind": "syslog", "ip": "10.20.0.2", "data": _b64(down)},
                               {"kind": "flow", "ip": "10.20.0.1", "data": _b64(flow)},
                               {"kind": "syslog", "ip": "10.20.0.3", "data": _b64(down)},      # tenant 2's device
                               {"kind": "syslog", "ip": "10.0.0.2", "data": _b64(down)},       # tenant 1, not this site
                               {"kind": "syslog", "ip": "10.20.0.2", "data": "%%not base64"}],
                 "polls": [{"connection_id": conn.id, "get": {"1.3.6.1.6.3.10.2.1.3.0": 1000}, "walk": walk},
                           {"connection_id": hq.id, "error": "no response"}]}                  # not this site's device
        stats = sites.ingest(db, _Agent(50, 1), batch, now=T0)
        assert stats == {"traps": 0, "syslog": 1, "flows": 1, "polls": 1, "dropped": 3, "bad": 1}
        assert db.query(NetAlarm).filter(NetAlarm.kind == "link_down").one().asset_id == a["br-sw-01"].id
        b = db.query(NetFlowBucket).one()
        assert b.exporter_asset_id == a["br-fw-01"].id and b.bytes == 5000 and b.tenant_id == 1
        assert db.query(NetIfSample).filter(NetIfSample.connection_id == conn.id).count() == 2
        assert db.query(NetAlarm).filter(NetAlarm.kind == "unreachable").count() == 0
        assert site.last_ingest["syslog"] == 1 and site.last_ingest_at == T0

        # an unreachable device reported by the collector raises the same alarm the central poller would
        sites.ingest(db, _Agent(50, 1), {"polls": [{"connection_id": conn.id, "error": "SNMP: no response"}]}, now=T0 + H)
        assert db.query(NetAlarm).filter(NetAlarm.kind == "unreachable").one().asset_id == a["br-sw-01"].id

        with pytest.raises(PermissionError):                                       # an agent without a site
            sites.ingest(db, _Agent(51, 1), {"datagrams": []})
        with pytest.raises(PermissionError):                                       # tenant 2 agent with the same id
            sites.ingest(db, _Agent(50, 2), {"datagrams": []})
        with pytest.raises(ValueError):
            sites.ingest(db, _Agent(50, 1), {"datagrams": [{}] * (sites.MAX_DATAGRAMS + 1)})

        # the HTTP entry point: bearer api_token of an enrolled, not revoked agent
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as e:
            router.collector_ingest({"datagrams": []}, None, db)
        assert e.value.status_code == 401
        with pytest.raises(HTTPException) as e:
            router.collector_ingest({"datagrams": []}, "Bearer wrong", db)
        assert e.value.status_code == 401


def test_mcp_tools_permissions_and_audit(monkeypatch):
    from grc.models import AuditLog, GRCUser, NetAlarm, NetMaintenance
    monkeypatch.setattr(alarms, "_deliver", lambda *a, **k: None)
    with scratch_session(full_schema=True) as db:
        a = _setup(db)
        viewer = GRCUser(username="viewer", email="viewer@t1.test", is_active=True)
        boss = GRCUser(username="boss", email="boss@t1.test", is_active=True)                   # primary contact = admin
        db.add_all([viewer, boss])
        al = alarms.raise_alarm(db, 1, "down:x", kind="unreachable", source="poll", severity="critical", title="dc-01 down",
                                asset_id=a["dc-01"].id)
        other = alarms.raise_alarm(db, 2, "down:y", kind="unreachable", source="poll", severity="critical", title="t2 down",
                                   asset_id=a["other-sw"].id)
        db.commit()

        def call(user, name, args, tids=(1,)):
            r = mcp.handle_for(db, list(tids), user, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                      "params": {"name": name, "arguments": args}})["result"]
            return r["isError"], json.loads(r["content"][0]["text"])

        listed = mcp.handle_for(db, [1], viewer, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        ro = {t["name"]: t["annotations"]["readOnlyHint"] for t in listed}
        assert ro["list_active_alarms"] and ro["path_trace"] and not ro["acknowledge_alarm"] and not ro["open_maintenance"]

        err, data = call(viewer, "list_active_alarms", {})
        assert not err and [x["id"] for x in data["items"]] == [al.id]                  # tenant 2's alarm not visible
        err, data = call(viewer, "device_status", {"asset_id": a["dc-01"].id})
        assert not err and data["reachable"] is False
        assert call(viewer, "device_status", {"asset_id": a["other-sw"].id})[0]          # other tenant's device
        err, data = call(viewer, "acknowledge_alarm", {"alarm_id": al.id, "note": "on it"})
        assert err and "permission" in data["error"] and al.state == "open"
        assert call(viewer, "open_maintenance", {"name": "x", "hours": 2})[0]

        err, data = call(boss, "acknowledge_alarm", {"alarm_id": al.id, "note": "on it"})
        assert not err and data["alarm"]["state"] == "acknowledged" and al.comments[-1]["text"] == "on it"
        assert call(boss, "acknowledge_alarm", {"alarm_id": other.id})[0]               # other tenant's alarm
        err, data = call(boss, "open_maintenance", {"name": "switch swap", "hours": 2, "asset_ids": [a["dc-01"].id]})
        assert not err and db.query(NetMaintenance).filter(NetMaintenance.tenant_id == 1).count() == 1
        assert call(boss, "open_maintenance", {"name": "x", "hours": 2, "asset_ids": [a["other-sw"].id]})[0]
        acts = {(x.action, x.user_id) for x in db.query(AuditLog).all()}
        assert acts == {("mcp:acknowledge_alarm", boss.id), ("mcp:open_maintenance", boss.id)}
        err, data = call(viewer, "top_talkers", {"hours": 24, "by": "internet"})
        assert not err and data["top"] == []
        assert call(viewer, "top_talkers", {"by": "nonsense"})[0]
        err, data = call(viewer, "service_availability", {})
        assert not err and data["items"] == []
        assert not db.query(NetAlarm).filter(NetAlarm.tenant_id == 2, NetAlarm.state != "open").count()


def test_db_health_mcp_unchanged():
    from grc.modules.db_health import mcp_server
    init = mcp_server.handle(None, [1], {"jsonrpc": "2.0", "id": 1, "method": "initialize"})["result"]
    tools = mcp_server.handle(None, [1], {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert init["serverInfo"]["name"] == "caiva-db-health" and all(t["annotations"]["readOnlyHint"] for t in tools)
    assert {t["name"] for t in tools} == set(mcp_server.TOOLS)


def test_agent_netcollect_batches_and_keeps_on_failure(monkeypatch):
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent"))
    from complyverse_agent import netcollect as nc
    sent = []
    monkeypatch.setattr(nc, "load_config", lambda: {"backend_url": "https://caiva.example"})
    monkeypatch.setattr(nc.vault, "get_api_token", lambda: "tok")
    c = nc.Collector()
    for _ in range(nc.BATCH + 5):
        c.buf.append({"kind": "syslog", "ip": "10.20.0.2", "data": "eA=="})

    def fail(url, body, token, timeout):
        raise nc.TransportError(0, "network down")
    monkeypatch.setattr(nc, "post", fail)
    c.flush()
    assert len(c.buf) == nc.BATCH + 5 and c.stats["errors"] == 1                  # nothing lost while the server is away
    monkeypatch.setattr(nc, "post", lambda url, body, token, timeout: sent.append((url, len(body["datagrams"]), token)))
    c.flush()
    assert sent == [("https://caiva.example/grc/netsvc/collector/ingest", nc.BATCH, "tok"),
                    ("https://caiva.example/grc/netsvc/collector/ingest", 5, "tok")] and not c.buf
