"""One priority scale (P1 – Critical … P5 – Planning) and one SLA source of truth.

Covers the boot heal (renames keep ids, P4 exists and maps, workbook row wins,
one row per process x code, idempotent), the old names stored as text, and the
proof the owner asked for: change P2's resolution time in Settings -> a new P2
ticket gets that deadline.
"""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-sla-unify")

from datetime import datetime, time, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, HDPriorityMatrix, HDSavedReply, HDServiceDay, HDServiceLevelAgreement, HDServiceLevelPriority,
    HDSLATarget, HDTicket, HDTicketPriority, HDView,
)
from grc.modules.helpdesk_native import governance_admin as gov, sla, sla_unify
from grc.modules.helpdesk_native.tickets import priority_name_from_matrix

T = 1
LEGACY = [("Urgent", "Urgent", "P1"), ("High", "High", "P2"), ("Medium", "Medium", "P3"),
          ("Low", "Low", "P4"), ("Planning", "Low", "P5")]


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketPriority, HDSLATarget, HDServiceLevelAgreement, HDServiceLevelPriority,
              HDServiceDay, HDSavedReply, HDView, HDPriorityMatrix, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _legacy_priorities(db, codes=True):
    rows = {n: HDTicketPriority(tenant_id=T, name=n, level=lv, code=c if codes else None)
            for n, lv, c in LEGACY}
    db.add_all(rows.values())
    db.commit()
    return {n: r.id for n, r in rows.items()}


def _target(db, process, label, code, window, resp, reso, batch=None):
    db.add(HDSLATarget(tenant_id=T, process=process, priority_label=label, priority_code=code,
                       service_window=window, response_minutes=resp, resolution_minutes=reso,
                       source_batch_id=batch))


def _live_like_targets(db):
    """The local tenant's duplicated shape: workbook P1..P5 + seeded Urgent..Low (Low as P5)."""
    for code, wb, (resp, reso), win in (("P1", "P1 – Critical", (15, 240), "24x7"),
                                        ("P2", "P2 – High", (30, 480), "24x7"),
                                        ("P3", "P3 – Medium", (240, 960), "business hours"),
                                        ("P4", "P4 – Low", (480, 2400), "business hours"),
                                        ("P5", "P5 – Planning", (480, 4800), "business hours")):
        _target(db, "incident", wb, code, win, resp, reso, batch=1)
    for label, code, resp, reso in (("Urgent", "P1", 60, 240), ("High", "P2", 120, 480),
                                    ("Medium", "P3", 240, 1440), ("Low", "P5", 480, 2880)):
        _target(db, "incident", label, code, "24x7", resp, reso)
        _target(db, "change", label, code, "24x7", resp * 4, reso * 6)
    _target(db, "change", "Emergency", None, "24x7", 960, 7200, batch=1)
    db.commit()


def _policy(db, process, pids):
    s = HDServiceLevelAgreement(tenant_id=T, service_level=f"{process} SLA", enabled=True,
                                condition=f"doc.process == '{process}'", apply_sla_for_resolution=True)
    s.priorities = [HDServiceLevelPriority(priority_id=pid, default_priority=(i == 2),
                                           response_time=3600.0, resolution_time=14400.0)
                    for i, pid in enumerate(pids)]
    s.service_days = [HDServiceDay(workday=d, start_time=time(9), end_time=time(17))
                      for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")]
    db.add(s)
    db.commit()
    return s


def _rows(db, process):
    return {t.priority_code or t.priority_label: t for t in db.query(HDSLATarget).filter_by(process=process)}


# ─── priorities ──────────────────────────────────────────────────────────────
def test_unify_renames_priorities_keeping_ids_so_tickets_keep_them(db):
    ids = _legacy_priorities(db)
    tk = HDTicket(tenant_id=T, subject="x", process="incident", priority_id=ids["High"])
    db.add(tk); db.commit()

    sla_unify.unify(db, T)

    got = {p.id: (p.name, p.code, p.rank) for p in db.query(HDTicketPriority)}
    assert got == {ids["Urgent"]: ("P1 – Critical", "P1", 1), ids["High"]: ("P2 – High", "P2", 2),
                   ids["Medium"]: ("P3 – Medium", "P3", 3), ids["Low"]: ("P4 – Low", "P4", 4),
                   ids["Planning"]: ("P5 – Planning", "P5", 5)}
    db.refresh(tk)
    assert tk.priority.name == "P2 – High"


def test_uncoded_legacy_rows_get_codes_and_missing_p5_is_created(db):
    for n in ("Urgent", "High", "Medium", "Low"):
        db.add(HDTicketPriority(tenant_id=T, name=n, level=n))
    db.commit()
    low_id = db.query(HDTicketPriority).filter_by(name="Low").one().id

    sla_unify.unify(db, T)

    assert db.get(HDTicketPriority, low_id).code == "P4"          # Low is P4, never P5
    assert [p.name for p in db.query(HDTicketPriority).order_by(HDTicketPriority.rank)] == [
        "P1 – Critical", "P2 – High", "P3 – Medium", "P4 – Low", "P5 – Planning"]


def test_matrix_fallback_uses_the_five_levels():
    assert priority_name_from_matrix("high", "high") == "P1 – Critical"
    assert priority_name_from_matrix("medium", "low") == "P4 – Low"
    assert priority_name_from_matrix("low", "low") == "P5 – Planning"


# ─── SLA targets ─────────────────────────────────────────────────────────────
def test_one_row_per_code_workbook_wins_and_p4_p5_fixed(db):
    _legacy_priorities(db)
    _live_like_targets(db)

    sla_unify.unify(db, T)

    inc = _rows(db, "incident")
    assert sorted(inc) == ["P1", "P2", "P3", "P4", "P5"]          # the 4 seeded duplicates are gone
    assert (inc["P1"].priority_label, inc["P1"].response_minutes, inc["P1"].resolution_minutes) == (
        "P1 – Critical", 15, 240)                                 # workbook values, not the seeded 60/240
    chg = _rows(db, "change")
    assert sorted(chg) == ["Emergency", "P1", "P2", "P3", "P4", "P5"]
    assert chg["P4"].priority_label == "P4 – Low" and chg["P4"].response_minutes == 480 * 4  # old 'Low'
    assert (chg["P5"].response_minutes, chg["P5"].resolution_minutes) == (
        chg["P4"].response_minutes, chg["P4"].resolution_minutes)   # what Planning already got
    assert chg["P4"].service_window == "business hours"           # seeded numbers were business hours
    assert chg["Emergency"].priority_code is None                 # change-type row untouched


def test_unify_is_idempotent(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])

    assert sla_unify.unify(db, T) > 0
    snap = sorted((t.process, t.priority_label, t.response_minutes) for t in db.query(HDSLATarget))
    assert sla_unify.unify(db, T) == 0
    assert sorted((t.process, t.priority_label, t.response_minutes) for t in db.query(HDSLATarget)) == snap
    assert db.query(HDTicketPriority).count() == 5


def test_old_names_stored_as_text_are_renamed(db):
    _legacy_priorities(db)
    s = HDServiceLevelAgreement(tenant_id=T, service_level="VIP", enabled=True,
                                condition="doc.priority in ['High', 'Urgent'] and doc.status == 'Open'")
    db.add(s)
    db.add(HDSavedReply(tenant_id=T, title="m", message="hi",
                        actions=[{"action_type": "Set Priority", "value": "Low"},
                                 {"action_type": "Add Tag", "value": "High"}]))
    db.add(HDView(tenant_id=T, label="v", filters='{"priority": "Urgent", "status": "Open"}'))
    db.commit()

    sla_unify.unify(db, T)

    assert s.condition == "doc.priority in ['P2 – High', 'P1 – Critical'] and doc.status == 'Open'"
    assert db.query(HDSavedReply).one().actions == [{"action_type": "Set Priority", "value": "P4 – Low"},
                                                    {"action_type": "Add Tag", "value": "High"}]
    assert json.loads(db.query(HDView).one().filters) == {"priority": "P1 – Critical", "status": "Open"}


# ─── one source of truth: settings == engine ─────────────────────────────────
def test_settings_p2_resolution_change_reaches_a_new_p2_ticket(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    pol = _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])
    sla_unify.unify(db, T)
    assert {r.priority_id: r.resolution_time for r in pol.priorities}[ids["P2"]] == 480 * 60

    p2 = _rows(db, "incident")["P2"]
    gov.update_sla_target(db, T, p2.id, gov.SLATargetUpdate(resolution_minutes=600))
    assert db.query(AuditLog).filter_by(action="sla_target.update").count() == 1

    start = datetime(2026, 11, 27, 13, 0)   # Friday 18:00 PKT — outside business hours
    tk = HDTicket(tenant_id=T, subject="x", process="incident", status_category="Open",
                  priority_id=ids["P2"], service_level_agreement_creation=start, created_at=start)
    db.add(tk); db.flush()
    sla.recompute(db, tk)
    assert tk.sla_id == pol.id
    assert tk.resolution_by == start + timedelta(minutes=600)    # 24x7 target: round the clock
    assert tk.response_by == start + timedelta(minutes=30)


def test_business_hours_target_counts_working_time(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])
    sla_unify.unify(db, T)

    start = datetime(2026, 11, 27, 10, 0)   # Friday 15:00 PKT; P3 response 240 business minutes
    tk = HDTicket(tenant_id=T, subject="x", process="incident", status_category="Open",
                  priority_id=ids["P3"], service_level_agreement_creation=start, created_at=start)
    db.add(tk); db.flush()
    sla.recompute(db, tk)
    assert tk.response_by == datetime(2026, 11, 30, 6, 0)        # 2h Fri + 2h Mon -> Mon 11:00 PKT


def test_planning_ticket_is_driven_by_the_policy_too(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    pol = _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])
    sla_unify.unify(db, T)
    assert ids["P5"] in {r.priority_id for r in pol.priorities}  # P5 row mirrored in


def test_policy_edit_writes_back_to_targets(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    pol = _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])
    sla_unify.unify(db, T)
    rows = [{"priority_id": r.priority_id, "default_priority": bool(r.default_priority),
             "response_time": r.response_time, "resolution_time": r.resolution_time}
            for r in pol.priorities]
    for r in rows:
        if r["priority_id"] == ids["P2"]:
            r["response_time"] = 45 * 60
    sla.update_sla(db, T, str(pol.id), {"service_level": pol.service_level, "priorities": rows})
    assert _rows(db, "incident")["P2"].response_minutes == 45


def test_priority_target_cannot_be_deleted_or_duplicated(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    sla_unify.unify(db, T)
    with pytest.raises(HTTPException) as e:
        gov.delete_sla_target(db, T, _rows(db, "incident")["P2"].id)
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        gov.create_sla_target(db, T, gov.SLATargetCreate(process="incident", priority_label="High",
                                                         service_window="24x7", response_minutes=1))
    assert e.value.status_code == 409
    gov.delete_sla_target(db, T, _rows(db, "change")["Emergency"].id)  # a change-type row can go


def test_sla_preview_accepts_canonical_code_and_legacy_names(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])
    sla_unify.unify(db, T)
    for name in ("P3 – Medium", "Medium"):
        assert sla.sla_preview(db, T, "incident", name)["response"] == "4h"


def test_priority_preview_matches_create_and_the_engine(db, monkeypatch):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])
    db.add(HDPriorityMatrix(tenant_id=T, impact="medium", urgency="low", priority_id=ids["P4"]))
    db.commit()
    sla_unify.unify(db, T)
    monkeypatch.setattr(sla_unify, "tenant_id", lambda _db: T)

    got = sla_unify.priority_preview(impact="medium", urgency="low", process="incident", db=db, _=True)
    assert (got["priority"], got["code"], got["response"], got["resolution"], got["window"]) == (
        "P4 – Low", "P4", "8h", "1d 16h", "business hours")
    assert got["hint"]                                            # plain requester wording
    none = sla_unify.priority_preview(impact="bogus", urgency="low", process="incident", db=db, _=True)
    assert none["priority"] is None


def test_policy_list_shows_the_calendar_the_engine_uses_per_priority(db):
    """Settings -> SLA policies and Priority targets must say the same thing: a 24x7 target
    runs its policy row round the clock, every other row uses the policy's working days."""
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    _policy(db, "incident", [ids[c] for c in ("P1", "P2", "P3", "P4")])
    sla_unify.unify(db, T)

    pol = next(s for s in sla.list_sla(db, T)["slas"] if s["process"] == "incident")
    flags = {p["code"]: p["round_the_clock"] for p in pol["priorities"]}
    assert flags == {"P1": True, "P2": True, "P3": False, "P4": False, "P5": False}
    for code, always in flags.items():   # the listing agrees with the engine, ticket by ticket
        tk = HDTicket(tenant_id=T, subject="x", process="incident", priority_id=ids[code])
        db.add(tk); db.flush()
        s = db.get(HDServiceLevelAgreement, int(pol["name"]))
        assert sla_unify.round_the_clock(db, tk, s) is always, code


def test_policy_without_a_process_condition_never_claims_24x7(db):
    _legacy_priorities(db)
    _live_like_targets(db)
    ids = {p.code: p.id for p in db.query(HDTicketPriority)}
    s = HDServiceLevelAgreement(tenant_id=T, service_level="Gold", enabled=True, condition="doc.vip == 1",
                                apply_sla_for_resolution=True)
    s.priorities = [HDServiceLevelPriority(priority_id=ids["P1"], response_time=60.0, resolution_time=600.0)]
    db.add(s); db.commit()
    gold = next(x for x in sla.list_sla(db, T)["slas"] if x["service_level"] == "Gold")
    assert gold["process"] is None and gold["priorities"][0]["round_the_clock"] is False
