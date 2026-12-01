"""Knowledge first for "Fill with AI" (owner, 2026-11-30): before the LLM is asked, look for a published KB
article or a resolved ticket about the same problem. A strong match settles the fields it can (category,
subcategory, type, team, department, impact / urgency, the request category, and the solution text where the
form has a field for it); the LLM is asked only for the fields it left open (ai_assist.run).

A match must clear ``ai_relevance.KB_MATCH_FLOOR`` (most of the article title's / ticket subject's words are in
what was typed) and share a meaningful term with it, so a vague hit never fills a form. A value is taken only
when it is one of the field's real options for this tenant, and never over what the person already set.
Pure lookups: nothing is written. Private to the Help Desk AI-assist path.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import HDArticle, HDTicket
from . import ai_relevance
from .html_sanitize import html_to_text

SOURCE = "knowledge base"
NO_FIX_CODES = ("Duplicate", "Cancelled by requester")  # = kb_capture.DEFAULT_SKIP: endings that record no fix
MAX_CANDIDATES = 400        # newest published articles / resolved tickets compared
SOLUTION_FIELDS = ("workaround", "solution", "resolution", "steps", "notes")  # notes: the Resolve dialog  # text fields a KB solution may fill
_CATEGORY_COLUMN = {"incident": "incident_category_id", "problem": "problem_category_id",
                    "change": "change_category_id"}


MIN_SHARED = 2  # r13 (#82): one shared word ("install") made "Installation" a 95% match for a CVE remediation


def _score(title: str, text: str) -> float:
    """The share of the title's words in the text; 0 unless they share MIN_SHARED meaningful terms."""
    if len(ai_relevance.terms(title) & ai_relevance.terms(text)) < MIN_SHARED:
        return 0.0
    return ai_relevance.overlap(title, text)


def confidence(title: str, text: str, score: float) -> float:
    """How sure the match is, from the match itself: the title coverage weighted by how many meaningful terms
    are shared (FULL_MATCH of them = full weight), capped at 0.95. Two shared terms = Medium at best."""
    shared = len(ai_relevance.terms(title) & ai_relevance.terms(text))
    return round(min(0.95, 0.5 + 0.45 * score * min(1.0, shared / ai_relevance.FULL_MATCH)), 2)


def find(db: Session, tid, text: str, exclude_ticket: Optional[int] = None) -> Optional[dict]:
    """The best article or resolved ticket at or above the floor (an article wins a tie), else None."""
    best: Optional[dict] = None
    arts = (db.query(HDArticle).filter(HDArticle.tenant_id == tid, HDArticle.status == "Published")
            .order_by(HDArticle.updated_at.desc()).limit(MAX_CANDIDATES).all())
    for a in arts:
        s = _score(a.title or "", text)
        if s >= ai_relevance.KB_MATCH_FLOOR and (best is None or s > best["score"]):
            best = {"kind": "article", "score": s, "conf": confidence(a.title or "", text, s), "obj": a, "title": a.title,
                    "name": str(a.id), "url": f"/helpdesk/kb/{a.id}"}
    q = (db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.status_category == "Resolved",
                                   HDTicket.resolution_details.isnot(None)))
    q = q.filter(HDTicket.cancelled_on.is_(None))  # cancelled is not resolved
    # "Cancelled by requester" / "Duplicate" endings carry no fix (prod verify5: one was copied as a resolution)
    q = q.filter(or_(HDTicket.resolution_code.is_(None), HDTicket.resolution_code.notin_(NO_FIX_CODES)))
    if exclude_ticket:
        q = q.filter(HDTicket.id != exclude_ticket)
    for t in q.order_by(HDTicket.resolution_date.desc()).limit(MAX_CANDIDATES).all():
        s = _score(t.subject or "", text)
        if s >= ai_relevance.KB_MATCH_FLOOR and (best is None or s > best["score"]):
            best = {"kind": "ticket", "score": s, "conf": confidence(t.subject or "", text, s), "obj": t, "title": t.subject,
                    "name": str(t.id), "url": f"/helpdesk/tickets/{t.id}"}
    return best


def _ticket_candidates(db: Session, tid, t: HDTicket, parents: dict) -> dict:
    process = (t.process or "incident").lower()
    cat = getattr(t, _CATEGORY_COLUMN.get(process, ""), None) if process in _CATEGORY_COLUMN else None
    cat = str(cat) if cat else ""
    out = {
        "process": process,
        "category": parents.get(cat, cat), "subcategory": cat,
        "request_category": t.request_category or "", "request_subcategory": t.request_subcategory or "",
        "impact": t.impact or "", "urgency": t.urgency or "",
        "department": str(t.department_id) if t.department_id else "",
        "team": t.team.name if t.team is not None else "",
        "ticket_type": t.ticket_type.name if t.ticket_type else "",
        "priority": t.priority.name if t.priority else "",
        "code": t.resolution_code or "",  # the Resolve dialog: how that same problem ended
    }
    solution = html_to_text(t.workaround or t.resolution_details or "")
    for k in SOLUTION_FIELDS:
        out[k] = solution
    return out


def _article_candidates(a: HDArticle) -> dict:
    body = html_to_text(a.content or "")
    return {k: body for k in SOLUTION_FIELDS}


def ref(match: dict) -> dict:
    """What the UI shows for a match ("Knowledge match")."""
    return {"kind": match["kind"], "title": match["title"], "url": match["url"], "name": match["name"]}


def solution_text(match: dict) -> str:
    """The match's fix as plain text: the article body, or the resolved ticket's workaround / resolution."""
    obj = match["obj"]
    if match["kind"] == "article":
        return html_to_text(obj.content or "")
    return html_to_text(obj.workaround or obj.resolution_details or "")


def fill(db: Session, tid, offered: list, values: dict, match: dict, ctx: dict) -> list[dict]:
    """Suggestions (the ai_assist shape plus ``source`` and ``kb``) for the offered fields the match settles."""
    from . import ai_assist_forms as forms
    obj = match["obj"]
    if match["kind"] == "ticket":
        cand = _ticket_candidates(db, tid, obj, forms.subcategory_parent(db, tid, ctx))
        if cand["process"] != (values.get("process") or "incident").strip().lower():
            # category ids belong to one process's table: never carry them across processes
            cand.update(category="", subcategory="")
    else:
        cand = _article_candidates(obj)
    shown = ref(match)
    conf = match["conf"]  # from the match itself, never a fixed "High 95%"
    reason = f'From {"the knowledge-base article" if match["kind"] == "article" else "resolved ticket #" + match["name"]}: ' \
             f'{(match["title"] or "")[:80]}'
    out = []
    for f, opts in offered:
        want = str(cand.get(f.key) or "").strip()
        if not want or str(values.get(f.key) or "").strip():
            continue  # nothing to take, or the person already set it
        if f.kind == "choice":
            hit = next((o for o in (opts or []) if str(o[0]) == want or str(o[1]).lower() == want.lower()), None)
            if hit is None:
                continue  # not one of this form's real options
            value, label = (int(hit[0]) if f.as_int else hit[0]), hit[1]
        elif f.kind == "text":
            value = want[: f.max_chars]
            label = value[:80] + ("…" if len(value) > 80 else "")
        else:
            continue
        out.append({"field": f.key, "field_label": f.label, "value": value, "label": label,
                    "confidence": conf, "reason": reason, "source": SOURCE, "kb": shown})
    return out
