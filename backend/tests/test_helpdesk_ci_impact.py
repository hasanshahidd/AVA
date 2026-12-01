"""CI impact analysis across the CMDB dependency graph (r18, Halo row 55 / gap #7): the pure walk (cycles,
depth and node caps, direction by relationship type), the service criticality roll-up, the ticket and CMDB
endpoints (RBAC, tenant isolation, open incidents), the change-calendar overlap clash, the CAB escalation and the
change risk AI evidence (fake LLM, no network)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ci-impact")

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDApproval, HDApprovalVote, HDBusinessService, HDChangeFreeze, HDChangeRiskAssessment,
    HDChangeRiskMatrix, HDChangeType, HDCIRelationship, HDCIRelationshipType, HDCIType, HDConfigurationItem,
    HDRelease, HDTicket, HDTicketCI, HDTicketPriority, HDTicketStatus, Tenant, get_db,
)
from grc.modules.helpdesk_native import approvals, change_calendar, change_risk_ai, ci_impact as I, common
from grc.modules.helpdesk_native.rca.ai import client as ai_client


# ─── the pure walk ──────────────────────────────────────────────────────────────────────────────────────────
def _nb(adj):
    return lambda ids: {i: [(n, "to") for n in adj.get(i, ())] for i in ids}


def test_walk_is_cycle_safe_and_paths_are_shortest():
    adj = {1: [2], 2: [3], 3: [1, 4], 4: [2]}
    w = I.walk([1], _nb(adj))
    assert set(w["reached"]) == {1, 2, 3, 4} and w["truncated"] is False
    assert [c for c, _ in I.path_to(w["reached"], 4)] == [1, 2, 3, 4]
    assert w["reached"][1] == (0, None, None)


def test_walk_caps_depth_and_nodes_and_says_so():
    chain = {i: [i + 1] for i in range(1, 20)}
    w = I.walk([1], _nb(chain), max_depth=3)
    assert set(w["reached"]) == {1, 2, 3, 4} and w["truncated"] is True
    assert I.walk([1], _nb({1: [2]}), max_depth=1)["truncated"] is False   # exactly at the cap, nothing cut
    star = {1: list(range(2, 50))}
    w = I.walk([1], _nb(star), max_nodes=10)
    assert len(w["reached"]) == 10 and w["truncated"] is True


@pytest.mark.parametrize("code,name,want", [
    ("REL-RUNSON", "Runs on", "up"), ("REL-DEP", "Depends On", "up"), ("REL-INSTALLED", "Installed on", "up"),
    ("REL-HOST", "Hosted on", "up"), ("REL-PART", "Part of", "up"), ("REL-CONTAINS", "Contains", "down"),
    ("REL-HOSTS", "Hosts", "down"), ("REL-X", "Supports", "down"), ("REL-RUNSON", "", "up"),
    ("REL-LINK", "Connected to", None), ("REL-H", "Houses", None),
])
def test_relationship_direction(code, name, want):
    assert I.rel_direction(code, name) == want


def test_criticality_rollup_orders_most_critical_first():
    assert I.criticality_label("Tier 1") == "Critical" and I.criticality_label("HIGH") == "High"
    assert I.criticality_label(None) == "Not set"
    assert I.rollup(["low", "Tier 1", "critical", None, "Tier 3", "gold"]) == [
        {"criticality": "Critical", "count": 2}, {"criticality": "Medium", "count": 1},
        {"criticality": "Low", "count": 1}, {"criticality": "Gold", "count": 1}, {"criticality": "Not set", "count": 1}]


# ─── the tenant graph ─────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for t in (Tenant, GRCUser, AuditLog, HDTicketStatus, HDTicketPriority, HDTicket, HDTicketCI, HDCIType,
              HDConfigurationItem, HDCIRelationshipType, HDCIRelationship, HDBusinessService, HDChangeType,
              HDChangeRiskMatrix, HDChangeRiskAssessment, HDChangeFreeze, HDApproval, HDApprovalVote, HDRelease):
        t.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
    s.commit()
    yield s
    s.close()


def _ci(db, code, tid=1, **kw):
    c = HDConfigurationItem(tenant_id=tid, code=code, name=kw.pop("name", code.lower()), **kw)
    db.add(c)
    db.flush()
    return c


def _rt(db, code, name, inverse=None, tid=1):
    r = HDCIRelationshipType(tenant_id=tid, code=code, name=name, inverse_name=inverse)
    db.add(r)
    db.flush()
    return r


def _edge(db, s, t, rt):
    db.add(HDCIRelationship(source_ci_id=s.id, target_ci_id=t.id, rel_type_id=rt.id))
    db.flush()


def _estate(db):
    """host <-runs on- app <-depends on- api (serves Payments, Tier 1, PCI); app serves Intranet (low);
    host -connected to-> printer (not a dependency); retired job runs on host; Bank B's CI runs on host."""
    runs, dep = _rt(db, "REL-RUNSON", "Runs on", "Hosts"), _rt(db, "REL-DEP", "Depends On")
    link = _rt(db, "REL-LINK", "Connected to")
    pay = HDBusinessService(tenant_id=1, code="SVC-1", name="Payments", criticality="Tier 1")
    intranet = HDBusinessService(tenant_id=1, code="SVC-2", name="Intranet", criticality="low")
    db.add_all([pay, intranet])
    db.flush()
    host = _ci(db, "CI-HOST", name="db-host-01", criticality="high")
    app = _ci(db, "CI-APP", name="core-app", business_service_id=intranet.id, criticality="medium")
    api = _ci(db, "CI-API", name="card-api", business_service_id=pay.id, criticality="critical",
              attributes={"ava": {"compliance": {"pci": True}, "network": {"internet_facing": True}}})
    printer = _ci(db, "CI-PRN", name="printer")
    job = _ci(db, "CI-JOB", name="old-batch", status="retired")
    theirs = _ci(db, "CI-B", tid=2, name="bank-b-app")
    _edge(db, app, host, runs)
    _edge(db, api, app, dep)
    _edge(db, host, printer, link)
    _edge(db, job, host, runs)
    _edge(db, theirs, host, runs)   # a cross-tenant edge must never be walked
    _edge(db, host, api, dep)       # a cycle: host also depends on the api
    db.commit()
    return SimpleNamespace(host=host, app=app, api=api, printer=printer, job=job, theirs=theirs, pay=pay,
                           intranet=intranet)


def test_impact_walks_dependents_explains_paths_and_rolls_up_services(db):
    e = _estate(db)
    out = I.impact(db, 1, [e.host.id])
    assert [c["name"] for c in out["cis"]] == ["core-app", "card-api"]   # not printer, retired job or Bank B
    api = out["cis"][1]
    assert [(p["label"], p["name"]) for p in api["path"]] == [
        (None, "db-host-01"), ("Hosts", "core-app"), ("Supports", "card-api")]
    assert api["pci"] and api["internet_facing"] and api["criticality"] == "Critical"
    pay, intra = out["services"]
    assert (pay["name"], pay["criticality"], pay["pci"], pay["internet_facing"]) == ("Payments", "Critical", True, True)
    assert [p["name"] for p in pay["path"]] == ["db-host-01", "core-app", "card-api", "Payments"]
    assert pay["path"][-1]["label"] == "Serves"
    assert (intra["criticality"], intra["pci"]) == ("Low", False)
    assert out["by_criticality"]["services"] == [{"criticality": "Critical", "count": 1},
                                                 {"criticality": "Low", "count": 1}]
    assert out["truncated"] is False and out["pci"] is True


def test_impact_follows_direction_not_every_edge(db):
    e = _estate(db)
    out = I.impact(db, 1, [e.printer.id])   # the printer depends on nothing upstream of it
    assert out["cis"] == [] and out["services"] == []
    assert I.impact(db, 2, [e.host.id])["roots"] == []   # Bank B cannot start from Bank A's CI


# ─── endpoints ──────────────────────────────────────────────────────────────────────────────────────────────
def _client(db, monkeypatch, allowed, tid=1):
    monkeypatch.setattr(I, "tenant_id", lambda db: tid)

    def gate(name):
        def dep():
            if name not in allowed:
                raise HTTPException(status_code=403, detail="Permission denied")
            return True
        return dep

    app = FastAPI()
    app.include_router(I.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[common.require_view] = gate("view")
    app.dependency_overrides[common.require_settings_view] = gate("settings")
    return TestClient(app)


def test_ticket_impact_lists_downstream_and_open_incidents(db, monkeypatch):
    e = _estate(db)
    chg = HDTicket(tenant_id=1, subject="Patch db host", process="change", ci_id=e.host.id)
    inc = HDTicket(tenant_id=1, subject="Card API errors", process="incident", status_category="Open", ci_id=e.api.id)
    done = HDTicket(tenant_id=1, subject="Old outage", process="incident", status_category="Resolved", ci_id=e.api.id)
    db.add_all([chg, inc, done])
    db.commit()
    client = _client(db, monkeypatch, {"view"})
    got = client.get(f"/helpdesk/tickets/{chg.id}/impact").json()
    assert [s["name"] for s in got["services"]] == ["Payments", "Intranet"]
    assert got["open_incidents"]["count"] == 1 and got["open_incidents"]["items"][0]["name"] == str(inc.id)
    # the incident itself: what else it affects (the host depends on the api: the cycle comes back round, once)
    got = client.get(f"/helpdesk/tickets/{inc.id}/impact").json()
    assert [c["name"] for c in got["cis"]] == ["db-host-01", "core-app"]
    assert [(s["name"], s["direct"]) for s in got["services"]] == [("Payments", True), ("Intranet", False)]
    assert got["open_incidents"]["count"] == 0


def test_ticket_impact_needs_ticket_view_and_stays_in_the_tenant(db, monkeypatch):
    e = _estate(db)
    theirs = HDTicket(tenant_id=2, subject="Bank B change", process="change", ci_id=e.theirs.id)
    db.add(theirs)
    db.commit()
    assert _client(db, monkeypatch, set()).get(f"/helpdesk/tickets/{theirs.id}/impact").status_code == 403
    assert _client(db, monkeypatch, {"view"}).get(f"/helpdesk/tickets/{theirs.id}/impact").status_code == 404
    assert _client(db, monkeypatch, {"view"}).get("/helpdesk/tickets/not-a-number/impact").status_code == 404


def test_cmdb_ci_impact_needs_settings_view_and_stays_in_the_tenant(db, monkeypatch):
    e = _estate(db)
    assert _client(db, monkeypatch, {"view"}).get(f"/helpdesk/admin/cmdb/cis/{e.host.id}/impact").status_code == 403
    client = _client(db, monkeypatch, {"settings"})
    got = client.get(f"/helpdesk/admin/cmdb/cis/{e.host.id}/impact").json()
    assert got["roots"][0]["name"] == "db-host-01" and len(got["cis"]) == 2
    assert client.get(f"/helpdesk/admin/cmdb/cis/{e.theirs.id}/impact").status_code == 404
    assert client.get("/helpdesk/admin/cmdb/cis/abc/impact").status_code == 422


# ─── change calendar ────────────────────────────────────────────────────────────────────────────────────────
def test_calendar_flags_changes_whose_impact_sets_overlap(db):
    e = _estate(db)
    win = dict(planned_start=datetime(2026, 12, 5, 22), planned_end=datetime(2026, 12, 6, 2), approval_state="scheduled")
    a = HDTicket(tenant_id=1, subject="Patch host", process="change", ci_id=e.host.id, **win)
    b = HDTicket(tenant_id=1, subject="Upgrade api", process="change", ci_id=e.api.id, **win)
    c = HDTicket(tenant_id=1, subject="Printer firmware", process="change", ci_id=e.printer.id, **win)
    later = HDTicket(tenant_id=1, subject="Api again next week", process="change", ci_id=e.api.id,
                     planned_start=datetime(2026, 12, 12, 22), planned_end=datetime(2026, 12, 13, 1),
                     approval_state="scheduled")
    db.add_all([a, b, c, later])
    db.commit()
    rows = {r["subject"]: r for r in change_calendar.calendar(db, 1, None, None)["changes"]}
    assert rows["Patch host"]["clashes_with"] == [str(b.id)]           # host's impact reaches the api
    assert rows["Patch host"]["impact_clashes_with"] == [str(b.id)]
    assert rows["Upgrade api"]["clashes_with"] == [str(a.id)]
    assert rows["Printer firmware"]["clashes_with"] == []              # 'connected to' is not a dependency
    assert rows["Api again next week"]["clashes_with"] == []           # a different window never clashes


def test_calendar_same_ci_clash_is_not_reported_as_impact_only(db):
    e = _estate(db)
    win = dict(planned_start=datetime(2026, 12, 5, 22), planned_end=datetime(2026, 12, 6, 2), approval_state="scheduled")
    a = HDTicket(tenant_id=1, subject="One", process="change", ci_id=e.app.id, **win)
    b = HDTicket(tenant_id=1, subject="Two", process="change", ci_id=e.app.id, **win)
    db.add_all([a, b])
    db.commit()
    rows = {r["subject"]: r for r in change_calendar.calendar(db, 1, None, None)["changes"]}
    assert rows["One"]["clashes_with"] == [str(b.id)] and rows["One"]["impact_clashes_with"] == []


# ─── CAB escalation + risk AI ───────────────────────────────────────────────────────────────────────────────
def test_cab_escalates_when_only_a_downstream_ci_is_exposed(db):
    e = _estate(db)
    db.add(HDChangeType(tenant_id=1, code="standard", name="Standard", requires_cab=False, auto_approve=True))
    chg = HDTicket(tenant_id=1, subject="Patch host", process="change", change_type="standard", ci_id=e.host.id)
    plain = HDTicket(tenant_id=1, subject="Printer", process="change", change_type="standard", ci_id=e.printer.id)
    db.add_all([chg, plain])
    db.commit()
    req = approvals.requirements_for_change(db, 1, chg)
    assert req["kind"] == "cab" and req["escalation_reason"] == "CAB required: a downstream CI is internet-facing + PCI"
    assert approvals.requirements_for_change(db, 1, plain) is None


class FakeClient:
    def __init__(self, answer):
        self.calls, self.answer = [], answer
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps(self.answer), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test", usage=None)


def test_risk_ai_context_includes_downstream_services(db):
    e = _estate(db)
    chg = HDTicket(tenant_id=1, subject="Patch db host", process="change", change_type="normal", ci_id=e.host.id,
                   approval_state="draft")
    db.add(chg)
    db.commit()
    ev = [x for x in change_risk_ai.gather(db, 1, chg) if x["kind"] == "downstream"]
    assert len(ev) == 1 and "'Payments' (Critical, internet-facing, PCI)" in ev[0]["text"]
    assert "'Intranet' (Low)" in ev[0]["text"] and "2 dependent CI(s)" in ev[0]["text"]
    assert "bank-b" not in ev[0]["text"]
    fake = FakeClient({"impact": "0", "likelihood": "0", "level": "1", "confidence": 0.7, "summary": "Risky.",
                       "factors": [{"title": "Payments depends on it", "weight": "high", "evidence": [ev[0]["id"]]}],
                       "mitigations": ["Fail over first"]})
    out = change_risk_ai.assess(db, 1, chg.id, "cab@bank.test",
                                connection=ai_client.Connection(fake, "gpt-test", "tenant", ()))["assessment"]
    sent = fake.calls[0]["messages"][1]["content"]
    assert "Downstream impact via the CMDB" in sent and "Payments" in sent
    assert out["factors"][0]["evidence"][0]["kind"] == "downstream"
