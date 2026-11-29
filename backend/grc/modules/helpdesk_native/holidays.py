"""Named public holidays on a holiday list (RFP row 42, r5-ops).

A holiday list already stores dates (grc_hd_holiday) and the SLA engine already skips every
date on the list its policy uses (sla._holidays). The Settings screen could only generate
weekly offs, so a bank could not enter 14 August or Eid, whose date moves every year. These
endpoints add one named holiday, or a multi-day one (Eid: 3 days), and edit or delete it.
Each change re-flows the open tickets on every policy that uses the list (sla._recalculate_sla),
so their deadlines move at once.

  POST   /helpdesk/holiday-lists/{list}/holidays          {holiday_date, end_date?, description}
  PUT    /helpdesk/holiday-lists/{list}/holidays/{id}     {holiday_date, description}
  DELETE /helpdesk/holiday-lists/{list}/holidays/{id}
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, HDHoliday, get_db
from ...routers.auth_router import require_auth
from . import sla
from .audit import hd_audit
from .common import require_settings_manage, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

MAX_DAYS = 14  # one holiday entry spans at most two weeks (Eid is 3-4 days)


class HolidayBody(BaseModel):
    holiday_date: str = Field(..., max_length=10)
    end_date: Optional[str] = Field(None, max_length=10)
    description: str = Field(..., max_length=140)


def _fmt(d: date) -> str:
    return d.strftime("%d %b %Y").lstrip("0")


def _date(v: Optional[str]) -> Optional[date]:
    try:
        return sla._parse_date(v)
    except HTTPException:
        raise HTTPException(status_code=400, detail="That isn't a valid date. Use the date picker.")


def _days(body: HolidayBody) -> list:
    start = _date(body.holiday_date)
    end = _date(body.end_date) or start
    if not start:
        raise HTTPException(status_code=400, detail="Pick the date of the holiday.")
    if end < start:
        raise HTTPException(status_code=400, detail="The last day can't be before the first day.")
    if (end - start).days >= MAX_DAYS:
        raise HTTPException(status_code=400, detail=f"A holiday can cover at most {MAX_DAYS} days. "
                                                    "Add a longer break as separate holidays.")
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _name(body: HolidayBody) -> str:
    name = (body.description or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Give the holiday a name, for example Independence Day.")
    return name


def _list(db: Session, tid: int, name: str):
    hl = sla._get_holiday_list_row(db, tid, name)
    if not hl:
        raise HTTPException(status_code=404, detail="That holiday list no longer exists. Refresh the page.")
    return hl


def _holiday(hl, hid: int) -> HDHoliday:
    h = next((h for h in hl.holidays if h.id == hid), None)
    if not h:
        raise HTTPException(status_code=404, detail="That holiday no longer exists. Refresh the page.")
    return h


def _widen(hl, days: list) -> None:
    """A holiday outside the list's from/to range widens the range (it only bounds weekly offs)."""
    if hl.from_date and days[0] < hl.from_date:
        hl.from_date = days[0]
    if hl.to_date and days[-1] > hl.to_date:
        hl.to_date = days[-1]


def _save(db: Session, tid: int, hl, user: GRCUser, action: str, entity_id, after: dict) -> dict:
    hl.total_holidays = len(hl.holidays)
    db.commit()
    sla._recalculate_sla(db, tid, hl)  # open tickets on every policy using this list move now
    hd_audit(db, tenant_id=tid, actor_email=user.email, action=action, entity="holiday_list",
             entity_id=hl.id, after={"holiday_id": entity_id, **after})
    db.commit()
    return {"ok": True, "name": str(hl.id), "total_holidays": hl.total_holidays}


def add_holiday(db: Session, tid: int, list_name: str, body: HolidayBody, user: GRCUser) -> dict:
    hl = _list(db, tid, list_name)
    name, days = _name(body), _days(body)
    taken = {h.holiday_date: h for h in hl.holidays}
    clash = [d for d in days if d in taken and not taken[d].weekly_off]
    if clash:
        h = taken[clash[0]]
        raise HTTPException(status_code=409, detail=f"{_fmt(clash[0])} is already on this list as "
                                                    f"“{h.description or 'a holiday'}”. Edit that one instead.")
    last = max([h.idx or 0 for h in hl.holidays] or [0])
    for i, d in enumerate(days, start=1):
        if d in taken:  # a weekly off on that day becomes the named holiday
            taken[d].description, taken[d].weekly_off = name, False
        else:
            hl.holidays.append(HDHoliday(idx=last + i, holiday_date=d, description=name, weekly_off=False))
    _widen(hl, days)
    return _save(db, tid, hl, user, "holiday_list.holiday_add", None,
                 {"from": days[0].isoformat(), "to": days[-1].isoformat(), "days": len(days)})


def update_holiday(db: Session, tid: int, list_name: str, hid: int, body: HolidayBody, user: GRCUser) -> dict:
    hl = _list(db, tid, list_name)
    h = _holiday(hl, hid)
    name, days = _name(body), _days(body)
    if len(days) != 1:
        raise HTTPException(status_code=400, detail="Edit one day at a time. To add more days, use Add holiday.")
    other = next((x for x in hl.holidays if x.holiday_date == days[0] and x.id != h.id), None)
    if other:
        raise HTTPException(status_code=409, detail=f"{_fmt(days[0])} is already on this list as "
                                                    f"“{other.description or 'a holiday'}”.")
    before = h.holiday_date.isoformat()
    h.holiday_date, h.description, h.weekly_off = days[0], name, False
    _widen(hl, days)
    return _save(db, tid, hl, user, "holiday_list.holiday_update", h.id,
                 {"before": before, "date": days[0].isoformat()})


def delete_holiday(db: Session, tid: int, list_name: str, hid: int, user: GRCUser) -> dict:
    hl = _list(db, tid, list_name)
    h = _holiday(hl, hid)
    day = h.holiday_date.isoformat()
    hl.holidays.remove(h)  # delete-orphan cascade removes the row
    return _save(db, tid, hl, user, "holiday_list.holiday_delete", hid, {"date": day})


@router.post("/holiday-lists/{name}/holidays")
def add_holiday_ep(name: str, body: HolidayBody, db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return add_holiday(db, tenant_id(db), name, body, current_user)


@router.put("/holiday-lists/{name}/holidays/{hid}")
def update_holiday_ep(name: str, hid: int, body: HolidayBody, db: Session = Depends(get_db),
                      current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return update_holiday(db, tenant_id(db), name, hid, body, current_user)


@router.delete("/holiday-lists/{name}/holidays/{hid}")
def delete_holiday_ep(name: str, hid: int, db: Session = Depends(get_db),
                      current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return delete_holiday(db, tenant_id(db), name, hid, current_user)
