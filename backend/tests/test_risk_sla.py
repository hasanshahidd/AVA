"""Risk-level SLA (risk_posture/risk_sla.py): settings validation, the clock read from the daily snapshots, and the
admin-only, audited save."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AssetRiskSnapshot, AuditLog, GRCUser, Role, Tenant, UserRole
from grc.modules.risk_posture import risk_sla as S

TODAY = date(2026, 12, 14)


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    Tenant.__table__.metadata.create_all(eng, tables=[t.__table__ for t in (Tenant, AssetRiskSnapshot, AuditLog, GRCUser, Role, UserRole)])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add(Tenant(id=1, name="A", slug="a"))
    s.add_all([GRCUser(id=1, username="admin", email="a@x.test", is_active=True), GRCUser(id=2, username="viewer", email="v@x.test", is_active=True)])
    s.add_all([Role(id=1, name="Administrator"), Role(id=2, name="Viewer"), UserRole(user_id=1, role_id=1, tenant_id=1), UserRole(user_id=2, role_id=2, tenant_id=1)])
    s.commit()
    yield s
    s.close()


def _days(db, aid, bands):
    """bands[0] = today, bands[1] = yesterday, ... (None = no snapshot that day)."""
    for i, b in enumerate(bands):
        if b:
            db.add(AssetRiskSnapshot(tenant_id=1, asset_id=aid, asset_name=f"a{aid}", snapshot_date=TODAY - timedelta(days=i), band=b, score=50))
    db.commit()


def test_validate_fills_defaults_and_rejects_junk():
    assert S.validate({}) == {"enabled": True, "days": {"severe": 7, "elevated": 30, "watch": 90}}
    assert S.validate({"days": {"watch": None}})["days"]["watch"] is None          # empty = no deadline
    for bad in ({"days": {"severe": 0}}, {"days": {"severe": 2.5}}, {"days": {"severe": True}}, {"days": {"contained": 5}},
                {"enabled": "yes"}, {"other": 1}, [], {"days": {"severe": S.MAX_DAYS + 1}}):
        with pytest.raises(ValueError):
            S.validate(bad)


def test_the_clock_starts_on_the_first_day_of_the_run_at_this_level_or_worse(db):
    _days(db, 1, ["severe", "severe", "severe", "elevated", "contained"])   # severe for 3 days
    _days(db, 2, ["elevated", "severe", "severe", "elevated", "watch"])      # elevated since 4 days (worse counts too)
    _days(db, 3, ["severe"] * 10)                                            # severe for 10 days: overdue
    _days(db, 4, ["severe", None, None, "severe", "contained"])             # missing days count as unchanged
    rows = [{"id": 1, "band": {"label": "severe"}}, {"id": 2, "band": "elevated"}, {"id": 3, "band": {"label": "severe"}},
            {"id": 4, "band": {"label": "severe"}}, {"id": 5, "band": {"label": "contained"}}, {"id": 6, "band": {"label": "watch"}}]
    out = S.sla_status(db, 1, rows, today=TODAY)
    assert out[1] == {"level": "severe", "since": (TODAY - timedelta(days=2)).isoformat(), "days_allowed": 7,
                      "due": (TODAY + timedelta(days=5)).isoformat(), "days_left": 5, "overdue": False}
    assert (out[2]["since"], out[2]["days_left"]) == ((TODAY - timedelta(days=3)).isoformat(), 27)
    assert (out[3]["days_left"], out[3]["overdue"]) == (-2, True)
    assert out[4]["since"] == (TODAY - timedelta(days=3)).isoformat()
    assert 5 not in out                                                       # contained: no deadline
    assert out[6]["since"] == TODAY.isoformat()                               # no snapshot yet: starts today
    assert S.sla_status(db, 1, rows, {"enabled": False, "days": S.DEFAULT["days"]}, today=TODAY) == {}
    assert 6 not in S.sla_status(db, 1, rows, S.validate({"days": {"watch": None}}), today=TODAY)


def test_put_is_admin_only_validated_and_audited(db, monkeypatch):
    req = SimpleNamespace(state=SimpleNamespace(), client=None)
    monkeypatch.setattr(S, "get_user_primary_tenant", lambda u, d: 1)
    body = S.SlaBody(config={"days": {"severe": 3}})
    with pytest.raises(HTTPException) as denied:
        S.put_sla(body, req, db, db.get(GRCUser, 2))
    assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as bad:
        S.put_sla(S.SlaBody(config={"days": {"severe": -1}}), req, db, db.get(GRCUser, 1))
    assert bad.value.status_code == 422 and "risk_sla" not in (db.get(Tenant, 1).settings or {})
    assert S.put_sla(body, req, db, db.get(GRCUser, 1))["config"]["days"] == {"severe": 3, "elevated": 30, "watch": 90}
    got = S.get_sla(db, db.get(GRCUser, 1))
    assert got["is_custom"] and got["can_edit"] and got["config"]["days"]["severe"] == 3
    assert db.query(AuditLog).count() == 1
