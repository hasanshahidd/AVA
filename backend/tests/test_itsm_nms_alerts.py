"""NMS alert shapes (SolarWinds, PRTG, Zabbix, Nagios/Icinga, OpManager): a down alert opens
one incident linked to the CI by host/IP, a repeat is deduped into a note, and an up/recovery
alert adds a note or, with the alerts:auto_resolve scope, resolves the ticket. Help Desk
create/note/resolve are recording fakes, so this covers itsm_integrations logic only."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, ITAsset
from grc.models._60_helpdesk_native_models import HDTicket
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem
from grc.modules.helpdesk_native import replies as R
from grc.modules.helpdesk_native import tickets as T
from grc.modules.itsm_integrations import service as S
from grc.modules.itsm_integrations.models import ItsmAlertLink, ItsmApiKey

TID = 1

# (tool, down body, up body, expected source, expected fingerprint)
SHAPES = [
    ("solarwinds",
     {"tool": "solarwinds", "node": "core-sw01", "ip": "10.0.0.1", "alert": "Node down", "alert_id": "77",
      "severity": "Critical", "status": "Down", "event": "trigger", "message": "Node core-sw01 is Down"},
     {"tool": "solarwinds", "node": "core-sw01", "ip": "10.0.0.1", "alert": "Node down", "alert_id": "77",
      "status": "Up", "event": "reset"},
     "solarwinds", "77"),
    ("prtg",
     {"tool": "prtg", "sensorid": "2045", "device": "core-sw01", "host": "10.0.0.1", "sensor": "Ping",
      "status": "Down", "message": "Request timed out"},
     {"tool": "prtg", "sensorid": "2045", "device": "core-sw01", "host": "10.0.0.1", "sensor": "Ping", "status": "Up"},
     "prtg", "2045"),
    ("zabbix",
     {"tool": "zabbix", "event_id": "9911", "host": "core-sw01", "ip": "10.0.0.1", "trigger": "Unavailable by ICMP ping",
      "severity": "High", "value": "1", "status": "PROBLEM"},
     {"tool": "zabbix", "event_id": "9911", "host": "core-sw01", "ip": "10.0.0.1", "trigger": "Unavailable by ICMP ping",
      "value": "0", "status": "RESOLVED"},
     "zabbix", "9911"),
    ("nagios",
     {"tool": "nagios", "host": "core-sw01", "address": "10.0.0.1", "state": "DOWN", "type": "PROBLEM",
      "output": "PING CRITICAL - Packet loss = 100%"},
     {"tool": "nagios", "host": "core-sw01", "address": "10.0.0.1", "state": "UP", "type": "RECOVERY"},
     "nagios", "core-sw01:host"),
    ("icinga",
     {"tool": "icinga", "host": "core-sw01", "address": "10.0.0.1", "service": "ping4", "state": "CRITICAL",
      "type": "PROBLEM"},
     {"tool": "icinga", "host": "core-sw01", "address": "10.0.0.1", "service": "ping4", "state": "OK", "type": "RECOVERY"},
     "icinga", "core-sw01:ping4"),
    ("opmanager",
     {"tool": "opmanager", "device": "core-sw01", "ip": "10.0.0.1", "alarm_id": "A-5", "severity": "Critical",
      "category": "Switch", "message": "Device not responding"},
     {"tool": "opmanager", "device": "core-sw01", "ip": "10.0.0.1", "alarm_id": "A-5", "severity": "Clear",
      "category": "Switch", "message": "Device is responding"},
     "opmanager", "A-5"),
]


@pytest.fixture()
def db(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[ITAsset.__table__, HDTicket.__table__, HDConfigurationItem.__table__,
                                             ItsmApiKey.__table__, ItsmAlertLink.__table__])
    s = sessionmaker(bind=engine)()
    a = ITAsset(tenant_id=TID, name="core-sw01", asset_type="infrastructure", ip_address="10.0.0.1")
    s.add(a)
    s.commit()
    s.add(HDConfigurationItem(tenant_id=TID, code="CI-1", name="core-sw01", ava_asset_id=a.id))
    s.commit()
    yield s
    s.close()


@pytest.fixture()
def hd(db, monkeypatch):
    calls = {"created": [], "notes": [], "resolved": []}

    def create_ticket(db_, tid, payload, raised_by=None):
        t = HDTicket(tenant_id=tid, subject=payload["subject"], ci_id=payload.get("ci_id"), status_category="Open")
        db_.add(t)
        db_.commit()
        calls["created"].append(payload)
        return {"ok": True, "name": str(t.id)}

    def resolve(db_, tid, name, code, notes, notify_requester=False, actor_email=None, system=False):
        calls["resolved"].append((name, code, actor_email))
        calls.setdefault("system", []).append(system)
        return {"ok": True, "status": "Resolved", "notified": None}

    monkeypatch.setattr(T, "create_ticket", create_ticket)
    monkeypatch.setattr(T, "resolve", resolve)
    monkeypatch.setattr(R, "_add_comment", lambda db_, tid, t, content, author: calls["notes"].append((t.id, content)))
    return calls


def _key(db, *scopes):
    return S.create_key(db, TID, "NMS", ["alerts:ingest", *scopes], "admin@x")[0]


@pytest.mark.parametrize("tool,down,up,source,fp", SHAPES, ids=[s[0] for s in SHAPES])
def test_shape_normalizes_down_and_up(tool, down, up, source, fp):
    d, u = S.normalize_alert(down), S.normalize_alert(up)
    assert (d["source"], d["fingerprint"], d["status"]) == (source, fp, "firing")
    assert (u["source"], u["fingerprint"], u["status"]) == (source, fp, "resolved")
    assert d["severity"] in ("critical", "high") and "core-sw01" in d["title"]


@pytest.mark.parametrize("tool,down,up,source,fp", SHAPES, ids=[s[0] for s in SHAPES])
def test_down_opens_ci_linked_incident_then_dedups_then_up_notes(db, hd, tool, down, up, source, fp):
    row = _key(db)
    r1 = S.ingest_alert(db, TID, row, down)
    assert r1["action"] == "created" and r1["ci_linked"] is True
    assert hd["created"][0]["process"] == "incident" and hd["created"][0]["ci_id"]
    assert S.ingest_alert(db, TID, row, down)["action"] == "updated"        # dedup: no second ticket
    assert len(hd["created"]) == 1 and "2 times" in hd["notes"][-1][1]
    r3 = S.ingest_alert(db, TID, row, up)
    assert r3["action"] == "updated" and "cleared" in hd["notes"][-1][1]
    assert hd["resolved"] == []                                             # no auto-resolve scope


@pytest.mark.parametrize("tool,down,up,source,fp", SHAPES, ids=[s[0] for s in SHAPES])
def test_up_auto_resolves_when_key_allows(db, hd, tool, down, up, source, fp):
    row = _key(db, S.AUTO_RESOLVE)
    created = S.ingest_alert(db, TID, row, down)
    r = S.ingest_alert(db, TID, row, up)
    assert r["action"] == "resolved" and r["ticket_id"] == created["ticket_id"]
    assert hd["resolved"] == [(str(created["ticket_id"]), "Solved (permanently)", f"alert:{source}")]
    assert hd["system"] == [True] and "Recovery received" in hd["notes"][-1][1]  # r5-ops: system resolve + timeline


def test_refused_auto_resolve_falls_back_to_a_note(db, hd, monkeypatch):
    monkeypatch.setattr(T, "resolve", lambda *a, **k: {"ok": False, "error": "illegal transition"})
    row = _key(db, S.AUTO_RESOLVE)
    _, down, up, _, _ = SHAPES[2]
    S.ingest_alert(db, TID, row, down)
    assert S.ingest_alert(db, TID, row, up)["action"] == "updated"
    assert "could not be resolved automatically (illegal transition)" in hd["notes"][-1][1]


def test_up_with_no_open_ticket_is_ignored(db, hd):
    _, _, up, _, _ = SHAPES[1]
    assert S.ingest_alert(db, TID, _key(db, S.AUTO_RESOLVE), up)["action"] == "ignored"
    assert hd["created"] == [] and hd["resolved"] == []
