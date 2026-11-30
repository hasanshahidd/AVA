"""The incident memory's admin screen API (Avacom's memory routes): the backfill says how many resolved tickets it
would add before it runs and is idempotent; episodes are listed, searched and forgotten (audited), per tenant."""
import datetime

from test_helpdesk_rca import NOW, _inline, _ticket, ai, client, db, tenant  # noqa: F401 — shared fixtures

from grc.models import AuditLog


def _resolved(db, subject, tid=1):
    return _ticket(db, tid=tid, subject=subject, status_category="Resolved",
                   resolution_date=NOW - datetime.timedelta(days=1))


def test_backfill_counts_first_then_builds_each_resolved_ticket_once(db, client, ai):
    _resolved(db, "VPN drops every hour")
    _resolved(db, "Printer jammed on floor 3")
    _ticket(db, subject="Still open")
    _resolved(db, "Other bank's ticket", tid=2)
    assert client.get("/helpdesk/rca/memory/backfill").json() == {"resolved": 2, "missing": 2}

    counts = client.post("/helpdesk/rca/memory/backfill").json()
    assert counts["built"] == 2
    assert db.query(AuditLog).filter(AuditLog.action == "rca.memory_backfill").count() == 1
    assert client.get("/helpdesk/rca/memory/backfill").json()["missing"] == 0
    assert client.post("/helpdesk/rca/memory/backfill").json()["built"] == 0


def test_episodes_are_searched_and_forgotten(db, client, ai, tenant):
    vpn = _resolved(db, "VPN drops every hour")
    printer = _resolved(db, "Printer jammed on floor 3")
    client.post("/helpdesk/rca/memory/backfill")

    assert len(client.get("/helpdesk/rca/memory/episodes").json()["items"]) == 2
    [found] = client.get("/helpdesk/rca/memory/episodes", params={"q": "VPN"}).json()["items"]
    assert found["incident_id"] == vpn.id
    assert [e["incident_id"] for e in client.get("/helpdesk/rca/memory/episodes",
                                                 params={"q": f"#{vpn.id}"}).json()["items"]] == [vpn.id]

    tenant["tid"] = 2
    assert client.delete(f"/helpdesk/rca/memory/episodes/{found['id']}").status_code == 404
    tenant["tid"] = 1
    assert client.delete(f"/helpdesk/rca/memory/episodes/{found['id']}").status_code == 200
    assert db.query(AuditLog).filter(AuditLog.action == "rca.episode_forget").count() == 1
    assert [e["incident_id"] for e in client.get("/helpdesk/rca/memory/episodes").json()["items"]] == [printer.id]
    forgotten = client.get("/helpdesk/rca/memory/episodes", params={"forgotten": True}).json()["items"]
    assert [e["incident_id"] for e in forgotten] == [vpn.id]
