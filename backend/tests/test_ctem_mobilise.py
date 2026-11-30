"""CTEM in-platform mobilise on the CAIVA Workflows engine — hermetic (SQLite).

Assigning a dangerous finding must: stamp an owner, create a recommended
plan (so the mobilised counter sees it), open an approval only when an approver
is named, and stay idempotent. Approving advances the plan to `approved`, NEVER
`verified` — that stays the scanner path.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    CtemScope, GRCUser, ITAsset, Vulnerability, VulnerabilityAssetLink, VulnRemediationPlan,
)
from grc.modules.report_scheduler import mailer
from grc.modules.workflows import engine
from grc.models import WorkflowNotification as WfNotification
from grc.modules.workflows.models import WfApproval, WfEvent, WfRun, WfStep, WfWorkflow
from grc.services import ctem_mobilise as mob

TENANT = 1


@pytest.fixture
def db(monkeypatch):
    eng = create_engine("sqlite://")
    for m in (GRCUser, ITAsset, Vulnerability, VulnerabilityAssetLink, CtemScope, VulnRemediationPlan,
              WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfNotification):
        m.__table__.create(eng)
    s = sessionmaker(bind=eng)()
    monkeypatch.setattr(mailer, "resolve_smtp", lambda *a, **k: None)  # no SMTP: email step takes its error edge
    _seed(s)
    yield s
    s.close()


def _seed(db):
    db.add_all([
        GRCUser(id=7, username="owner", email="owner@t.test", display_name="Owner", is_active=True),
        GRCUser(id=8, username="fixer", email="fixer@t.test", display_name="Fixer", is_active=True),
        GRCUser(id=9, username="boss", email="boss@t.test", display_name="Boss", is_active=True),
        ITAsset(id=1, tenant_id=TENANT, name="pay-1", asset_type="server", status="active"),
        Vulnerability(id=10, tenant_id=TENANT, vuln_id="V-10", title="SQL injection", severity="high", status="open"),
        VulnerabilityAssetLink(vulnerability_id=10, asset_id=1),
        CtemScope(id=3, tenant_id=TENANT, name="Payments", membership_rule={"asset_ids": [1]}, created_by=7),
    ])
    db.commit()


def _mobilise(db, approver=9):
    return mob.mobilise_finding(db, tenant_id=TENANT, scope=db.get(CtemScope, 3), vuln_id=10,
                                assignee_user_id=8, approver_user_id=approver, actor_user_id=7)


def test_mobilise_assigns_creates_plan_and_approval(db):
    r = _mobilise(db)
    assert r["created"] is True and r["approval_request_id"]
    vuln = db.get(Vulnerability, 10)
    assert vuln.assigned_to == 8 and vuln.status == "in_progress"
    plan = db.query(VulnRemediationPlan).one()
    assert plan.status == "recommended" and plan.source == "workflow"
    run = db.query(WfRun).one()
    assert run.status == "waiting" and run.event_name == mob.TRIGGER
    appr = db.query(WfApproval).one()
    assert appr.status == "pending" and appr.approver_user_ids == [9]
    assert appr.meta["kind"] == mob.KIND
    # assignee got the bell; approver got the approval notification
    assert {n.user_id for n in db.query(WfNotification)} == {8, 9}
    assert db.query(WfWorkflow).one().system_key == mob.SYSTEM_KEY


def test_mobilise_without_approver_creates_no_approval(db):
    r = _mobilise(db, approver=None)
    assert r["created"] is True and r["approval_request_id"] is None and r["approver_user_id"] is None
    assert db.get(Vulnerability, 10).assigned_to == 8
    assert db.query(VulnRemediationPlan).one().status == "recommended"
    assert db.query(WfApproval).count() == 0
    assert r["status"] == "running"  # the task stays live until the scanner closes the finding


def test_mobilise_is_idempotent_while_running(db):
    r1 = _mobilise(db)
    r2 = _mobilise(db)
    assert r2["created"] is False and r2["workflow_instance_id"] == r1["workflow_instance_id"]
    assert db.query(WfRun).count() == 1 and db.query(WfApproval).count() == 1


def test_out_of_scope_finding_is_refused(db):
    db.add(Vulnerability(id=99, tenant_id=TENANT, vuln_id="V-99", title="out", severity="high", status="open"))
    db.commit()
    with pytest.raises(mob.MobiliseError) as ei:
        mob.mobilise_finding(db, tenant_id=TENANT, scope=db.get(CtemScope, 3), vuln_id=99,
                             assignee_user_id=8, approver_user_id=9, actor_user_id=7)
    assert ei.value.status_code == 409


def test_approval_advances_plan_to_approved_never_verified(db):
    r = _mobilise(db)
    run = engine.decide_approval(db, db.get(WfApproval, r["approval_request_id"]), approve=True, user_id=9)
    plan = db.query(VulnRemediationPlan).one()
    assert plan.status == "approved" and plan.verified_at is None and plan.approved_by_name == "Boss"
    assert run.status == "completed"
    assert mob.task_index(db, TENANT, [10])[10]["status"] == "completed"
    assert any(n.subject.startswith("Fix approved") for n in db.query(WfNotification).filter_by(user_id=8))


def test_rejection_does_not_approve_the_plan(db):
    r = _mobilise(db)
    engine.decide_approval(db, db.get(WfApproval, r["approval_request_id"]), approve=False, user_id=9)
    assert db.query(VulnRemediationPlan).one().status == "recommended"
    assert mob.task_index(db, TENANT, [10])[10]["status"] == "failed"
    # a rejected task is no longer live, so the finding can be mobilised again
    assert _mobilise(db)["created"] is True


def test_assignment_self_clears_when_scanner_closes_the_finding(db):
    # The CTEM Mobilise count follows the FINDING, not a button: when a re-scan
    # verifies the fix the finding leaves the open scope and drops out of the count.
    from grc.services.ctem_scopes import _cc_mobilise, scope_vulnerability_ids
    scope = db.get(CtemScope, 3)
    _mobilise(db, approver=None)
    open_ids = scope_vulnerability_ids(db, TENANT, scope.membership_rule)
    assert 10 in open_ids and _cc_mobilise(db, TENANT, open_ids)["assignments"] == 1
    db.query(Vulnerability).filter(Vulnerability.id == 10).update({"status": "auto_closed_fixed"},
                                                                 synchronize_session=False)
    db.commit()
    open_after = scope_vulnerability_ids(db, TENANT, scope.membership_rule)
    assert 10 not in open_after and _cc_mobilise(db, TENANT, open_after)["assignments"] == 0
