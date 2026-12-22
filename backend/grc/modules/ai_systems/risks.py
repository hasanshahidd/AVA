"""The AI risk register (gap 3): grc_risks rows, so AI risks sit in the one enterprise risk register. Never commits.

An AI risk is a Risk with register_type "AI" (made here) or source_type "ai_risk_import" (bridged from the uploaded
AI Risk Assessment template, routers/ai_risk_assessment_router.py). Its links live in template_fields:
{"ai_system_id", "ai_use_case_ticket_id"}. Score = likelihood x impact (1-5 each, inherent_score).
Suggested risks come from open AI findings (Vulnerabilities, plugin_family "AI Discovery"), one per finding title;
an accepted suggestion keeps the title in source_reference (source_type "ai_finding"), so it is not suggested again.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Dict, List, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from grc.models import Risk, Vulnerability

REGISTER = "AI"
IMPORTED = "ai_risk_import"
FROM_FINDING = "ai_finding"
MANUAL = "ai_register"
CATEGORIES = ["Data privacy", "Bias and fairness", "Wrong or unreliable output", "Security and misuse",
              "Transparency and explainability", "Regulatory", "Third party or vendor", "Operational"]
STATUSES = [("open", "Open"), ("mitigating", "Being mitigated"), ("accepted", "Accepted"), ("closed", "Closed")]
DONE = ("closed",)
FINDING_FAMILY = "AI Discovery"
OPEN_FINDING = ("open", "in_progress")
_IMPACT = {"critical": 5, "high": 4, "medium": 3, "low": 2, "info": 1}
MAX_SUGGESTIONS = 50
MAX_FINDINGS_READ = 5000


class NotFound(LookupError):
    pass


def level(score: Optional[float]) -> Optional[str]:
    """The band of a 1-25 score: low 1-4, medium 5-9, high 10-14, critical 15-25."""
    if score is None:
        return None
    return "critical" if score >= 15 else "high" if score >= 10 else "medium" if score >= 5 else "low"


def ai_risks(db: Session, tid: int):
    return db.query(Risk).filter(Risk.tenant_id == tid, or_(Risk.register_type == REGISTER, Risk.source_type == IMPORTED))


def get_risk(db: Session, tid: int, rid: int) -> Risk:
    r = ai_risks(db, tid).filter(Risk.id == rid).first()
    if r is None:
        raise NotFound("AI risk not found")
    return r


def _links(r: Risk) -> Dict[str, Any]:
    return r.template_fields if isinstance(r.template_fields, dict) else {}


def _day(v: Optional[datetime]) -> Optional[date]:
    return v.date() if isinstance(v, datetime) else v


def is_overdue(r: Risk, today: Optional[date] = None) -> bool:
    d = _day(r.review_date)
    return bool(d and r.status not in DONE and d < (today or date.today()))


def source_label(r: Risk) -> str:
    return {IMPORTED: "AI risk template", FROM_FINDING: "AI finding"}.get(r.source_type or "", "Entered here")


def view(r: Risk, people: Dict[int, str], systems: Dict[int, str], use_cases: Dict[int, str],
         today: Optional[date] = None) -> Dict[str, Any]:
    ln = _links(r)
    sid, uid = ln.get("ai_system_id"), ln.get("ai_use_case_ticket_id")
    score = r.inherent_score if r.inherent_score is not None else (
        r.inherent_likelihood * r.inherent_impact if r.inherent_likelihood and r.inherent_impact else None)
    return {
        "id": r.id, "title": r.title, "description": r.description, "category": r.risk_sub_category,
        "likelihood": r.inherent_likelihood, "impact": r.inherent_impact,
        "score": int(score) if score is not None else None, "level": level(score),
        "owner_user_id": r.owner_id, "owner": people.get(r.owner_id) if r.owner_id else None,
        "mitigation": r.treatment_plan, "review_date": _day(r.review_date).isoformat() if r.review_date else None,
        "overdue": is_overdue(r, today), "status": r.status or "open",
        "system": {"id": sid, "name": systems[sid]} if sid in systems else None,
        "use_case": {"ticket_id": uid, "subject": use_cases.get(uid)} if uid else None,
        "source": source_label(r), "source_type": r.source_type,
        "finding_key": r.source_reference if r.source_type == FROM_FINDING else None,
        "can_delete": r.source_type != IMPORTED,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


def list_risks(db: Session, tid: int) -> List[Dict[str, Any]]:
    from .models import AiSystem
    from .service import use_case_tickets, users
    rows = ai_risks(db, tid).order_by(Risk.inherent_score.desc().nullslast(), Risk.id.desc()).all()
    systems = dict(db.query(AiSystem.id, AiSystem.name).filter(AiSystem.tenant_id == tid))
    ucs = {t.id: t.subject for t in use_case_tickets(db, tid)}
    people, today = users(db), date.today()
    return [view(r, people, systems, ucs, today) for r in rows]


def _rollup(db: Session, tid: int, link: str) -> Dict[int, Dict[str, Any]]:
    out: Dict[int, Dict[str, Any]] = {}
    for r in ai_risks(db, tid).filter(or_(Risk.status.is_(None), Risk.status.notin_(DONE))).all():
        k = _links(r).get(link)
        if k is None:
            continue
        row = out.setdefault(k, {"open": 0, "top_score": None})
        row["open"] += 1
        if r.inherent_score is not None and (row["top_score"] is None or r.inherent_score > row["top_score"]):
            row["top_score"] = int(r.inherent_score)
    return out


def open_by_system(db: Session, tid: int) -> Dict[int, Dict[str, Any]]:
    return _rollup(db, tid, "ai_system_id")


def open_by_use_case(db: Session, tid: int) -> Dict[int, Dict[str, Any]]:
    return _rollup(db, tid, "ai_use_case_ticket_id")


def _score(v: Any, what: str) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 5:
        raise ValueError(f"Give the {what} from 1 to 5.")
    return v


def apply_risk(db: Session, tid: int, r: Risk, data: Dict[str, Any]) -> Risk:
    """Validate and copy the entered fields onto `r` (new or existing). Raises ValueError with a plain message."""
    from .service import check_user, get_system, use_case_tickets, NotFound as SystemNotFound
    title = (data.get("title") or "").strip()
    if not title:
        raise ValueError("Give the risk a title.")
    if data.get("category") not in CATEGORIES:
        raise ValueError("Pick a risk category.")
    if data.get("status") not in dict(STATUSES):
        raise ValueError("Pick a status.")
    li, im = _score(data.get("likelihood"), "likelihood"), _score(data.get("impact"), "impact")
    sid, uid = data.get("system_id"), data.get("use_case_ticket_id")
    if sid is not None:
        try:
            get_system(db, tid, sid)
        except SystemNotFound:
            raise ValueError("That AI system no longer exists.")
    if uid is not None and not use_case_tickets(db, tid, [uid]):
        raise ValueError("That use case is not a Help Desk AI use case of this organisation.")
    review = data.get("review_date")
    r.tenant_id = tid
    r.title = title[:255]
    r.description = (data.get("description") or "").strip() or None
    r.category = r.category or "technology"
    r.risk_category = r.risk_category or "technology"
    r.risk_sub_category = data["category"]
    r.inherent_likelihood, r.inherent_impact, r.inherent_score = li, im, float(li * im)
    r.owner_id = check_user(db, data.get("owner_user_id"))
    r.treatment_plan = (data.get("mitigation") or "").strip() or None
    r.review_date = datetime.combine(review, time()) if isinstance(review, date) else None
    r.status = data["status"]
    r.template_fields = {**_links(r), "ai_system_id": sid, "ai_use_case_ticket_id": uid}
    if r.source_type != IMPORTED:
        r.register_type = REGISTER
    if r.closed_at is None and r.status in DONE:
        r.closed_at = datetime.utcnow()
    elif r.status not in DONE:
        r.closed_at = None
    return r


def new_risk(db: Session, tid: int, data: Dict[str, Any]) -> Risk:
    key = (data.get("finding_key") or "").strip()[:255] or None
    r = Risk(source_type=FROM_FINDING if key else MANUAL, source_reference=key)
    apply_risk(db, tid, r, data)
    db.add(r)
    return r


def delete_risk(db: Session, r: Risk) -> None:
    if r.source_type == IMPORTED:
        raise ValueError("This risk came from the AI risk template upload; close it instead of deleting it.")
    db.delete(r)


def detach_system(db: Session, tid: int, sid: int) -> None:
    for r in ai_risks(db, tid).all():
        if _links(r).get("ai_system_id") == sid:
            r.template_fields = {**_links(r), "ai_system_id": None}


def suggestions(db: Session, tid: int) -> List[Dict[str, Any]]:
    """Risks worth registering, from open AI findings: one per finding title (the same issue on many hosts is one
    risk). Impact from the worst severity, likelihood from how many hosts have it. Titles already registered are left out."""
    taken = {k for (k,) in db.query(Risk.source_reference).filter(
        Risk.tenant_id == tid, Risk.source_type == FROM_FINDING, Risk.source_reference.isnot(None))}
    rows = (db.query(Vulnerability.id, Vulnerability.title, Vulnerability.severity, Vulnerability.affected_host,
                     Vulnerability.description, Vulnerability.recommendation)
            .filter(Vulnerability.tenant_id == tid, Vulnerability.plugin_family == FINDING_FAMILY,
                    Vulnerability.status.in_(OPEN_FINDING))
            .order_by(Vulnerability.id.desc()).limit(MAX_FINDINGS_READ).all())
    groups: Dict[str, Dict[str, Any]] = {}
    for vid, title, sev, host, desc, rec in rows:
        key = (title or "").strip()[:255]
        if not key or key in taken:
            continue
        g = groups.setdefault(key, {"finding_key": key, "title": key, "hosts": set(), "findings": 0, "impact": 1,
                                    "severity": "info", "description": desc, "mitigation": rec, "finding_ids": []})
        g["findings"] += 1
        g["finding_ids"].append(vid)
        if host:
            g["hosts"].add(host)
        im = _IMPACT.get((sev or "").lower(), 1)
        if im > g["impact"]:
            g["impact"], g["severity"] = im, (sev or "").lower()
    out = []
    for g in groups.values():
        n = max(len(g["hosts"]), 1)
        li = 2 if n == 1 else 3 if n <= 5 else 4 if n <= 20 else 5
        hosts = sorted(g.pop("hosts"))
        out.append({**g, "likelihood": li, "score": li * g["impact"], "level": level(li * g["impact"]),
                    "host_count": len(hosts), "hosts": hosts[:10], "finding_ids": g["finding_ids"][:20]})
    out.sort(key=lambda s: (-s["score"], -s["findings"], s["title"]))
    return out[:MAX_SUGGESTIONS]
