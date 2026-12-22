"""Small read-only answers about the AI systems register, for the compliance evidence checks (gap 1) and the AI
Overview. Each takes (db, tenant_id), never writes, and returns plain numbers or rows."""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from .models import AiSystem, AiUseCaseLink
from .risks import DONE, ai_risks, is_overdue, level, suggestions
from .service import list_use_cases


def systems_with_owner(db: Session, tid: int) -> Dict[str, int]:
    """AI systems in use (not retired) and how many of them have an owner."""
    rows = db.query(AiSystem.owner_user_id).filter(AiSystem.tenant_id == tid, AiSystem.stage != "retired").all()
    return {"total": len(rows), "with_owner": sum(1 for (o,) in rows if o)}


def open_risks_past_review(db: Session, tid: int, today: Optional[date] = None) -> List[Dict[str, Any]]:
    """Open AI risks whose review date has passed: [{id, title, review_date, score}]."""
    return [{"id": r.id, "title": r.title, "review_date": r.review_date.date().isoformat(),
             "score": int(r.inherent_score) if r.inherent_score is not None else None}
            for r in ai_risks(db, tid).all() if is_overdue(r, today)]


def summary(db: Session, tid: int, today: Optional[date] = None) -> Dict[str, Any]:
    """Everything the register can prove, in one dict."""
    systems = db.query(AiSystem).filter(AiSystem.tenant_id == tid).all()
    by_stage: Dict[str, int] = {}
    for s in systems:
        by_stage[s.stage] = by_stage.get(s.stage, 0) + 1
    used = [s for s in systems if s.stage != "retired"]
    ucs = list_use_cases(db, tid)
    risks = [r for r in ai_risks(db, tid).all() if r.status not in DONE]
    return {
        "systems": {"total": len(systems), "in_use": len(used), "by_stage": by_stage,
                    "with_owner": sum(1 for s in used if s.owner_user_id),
                    "with_criticality": sum(1 for s in used if s.criticality_item_id)},
        "use_cases": {"total": len(ucs), "approved": sum(1 for u in ucs if u["decision"] == "approved"),
                      "linked_to_system": db.query(AiUseCaseLink.id).filter(AiUseCaseLink.tenant_id == tid).count()},
        "risks": {"open": len(risks),
                  "high_or_critical": sum(1 for r in risks if level(r.inherent_score) in ("high", "critical")),
                  "past_review": sum(1 for r in risks if is_overdue(r, today)),
                  "without_owner": sum(1 for r in risks if not r.owner_id),
                  "suggested": len(suggestions(db, tid))},
    }
