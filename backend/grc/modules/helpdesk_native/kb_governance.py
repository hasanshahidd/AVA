"""KB governance (r18, Halo #29 / gap 8): version history for every article and the review cycle for
controlled documents.

Versions: every article save that changes its title, content, category, visibility or status writes one
immutable ``grc_hd_article_version`` row (who saved it, when). An article written before r18 gets its pre-edit
state as version 1 on its first save, so its history starts from what was there. "Restore this version" copies
an old version back through the ordinary save, so it is a new version, guarded and audited like any edit. No
route edits or deletes a version.

Controlled documents: an article is controlled when it, or its category, is marked so (Settings admins,
``helpdesk:settings:manage``). A save never publishes a controlled article, for agents or the portal: the author
saves a draft and submits it to a named reviewer, who approves (it is published with its own visibility, so a
public one reaches the portal; that approval is the portal's one approval) or rejects it with a comment. An edit
after submitting withdraws the submission. The reviewer may not approve a version they wrote. Each controlled
article has an owner and a review-due date; an approval moves the date on by REVIEW_CYCLE_DAYS unless the
reviewer sets one. Articles that are not controlled keep their behaviour exactly (owner decision: KB articles
auto-publish internally; one KB author's approval puts one on the portal, kb_capture.publish).
"""
from __future__ import annotations

import difflib
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDArticle, HDArticleCategory, HDArticleVersion, get_db
from ...routers.auth_router import require_auth
from . import kb
from .audit import hd_audit
from .common import iso, require_kb_author, require_kb_view, require_settings_manage, tenant_id
from .html_sanitize import html_to_text
from .kb_visibility import INTERNAL, PUBLIC

router = APIRouter(prefix="/helpdesk", tags=["Help Desk KB governance (native)"])

TRACKED = ("title", "content", "category_id", "visibility", "status")
PENDING, APPROVED, REJECTED = "pending", "approved", "rejected"
REVIEW_CYCLE_DAYS = 365
DIFF_MAX_LINES = 4000
CONTROLLED_MSG = ("This is a controlled document. Save it as a draft and submit it for review: "
                  "it is published when its named reviewer approves it.")


# ─── versions ───────────────────────────────────────────────────────────────
def snapshot(a: HDArticle) -> dict:
    """The tracked fields as they are now (+ ``at``, the article's last-saved time, for a first baseline)."""
    return {"title": a.title, "content": a.content, "category_id": a.category_id,
            "visibility": a.visibility or PUBLIC, "status": a.status or "Draft", "at": a.updated_at}


def _same(x: Optional[dict], y: Optional[dict]) -> bool:
    return x is not None and y is not None and all(x.get(k) == y.get(k) for k in TRACKED)


def _latest(db: Session, tid, article_id) -> Optional[HDArticleVersion]:
    return (db.query(HDArticleVersion).filter(HDArticleVersion.tenant_id == tid, HDArticleVersion.article_id == article_id)
            .order_by(HDArticleVersion.version.desc()).first())


def _category_name(db: Session, tid, category_id) -> Optional[str]:
    if category_id is None:
        return None
    return db.query(HDArticleCategory.category_name).filter(HDArticleCategory.tenant_id == tid,
                                                            HDArticleCategory.id == category_id).scalar()


def _add(db: Session, tid, article_id, snap: dict, n: int, author, note=None, when=None) -> HDArticleVersion:
    row = HDArticleVersion(tenant_id=tid, article_id=article_id, version=n, title=snap["title"], content=snap["content"],
                           category_id=snap["category_id"], category_name=_category_name(db, tid, snap["category_id"]),
                           visibility=snap["visibility"], status=snap["status"], author=author, note=note,
                           created_at=when or datetime.utcnow())
    db.add(row)
    return row


def record(db: Session, tid, a: HDArticle, before: Optional[dict], actor: Optional[str], note: Optional[str] = None) -> None:
    """Write the version this save made (none when nothing tracked changed). Call before the save's commit."""
    db.flush()  # a new article needs its id
    last = _latest(db, tid, a.id)
    n, prev = (last.version, {k: getattr(last, k) for k in TRACKED}) if last else (0, None)
    if last is None and before is not None:  # an article from before version history: its old state is version 1
        _add(db, tid, a.id, before, 1, a.author, "Before version history began", before.get("at"))
        n, prev = 1, before
    now = snapshot(a)
    if not _same(now, prev):
        _add(db, tid, a.id, now, n + 1, actor, note)


def _meta(v: HDArticleVersion) -> dict:
    return {"version": v.version, "title": v.title, "status": v.status, "visibility": v.visibility,
            "category": v.category_name, "author": v.author, "note": v.note, "created": iso(v.created_at)}


def list_versions(db: Session, tid, a: HDArticle) -> list:
    rows = (db.query(HDArticleVersion).filter(HDArticleVersion.tenant_id == tid, HDArticleVersion.article_id == a.id)
            .order_by(HDArticleVersion.version.desc()).all())
    return [_meta(v) for v in rows]


def get_version(db: Session, tid, a: HDArticle, n: int) -> HDArticleVersion:
    v = (db.query(HDArticleVersion).filter(HDArticleVersion.tenant_id == tid, HDArticleVersion.article_id == a.id,
                                           HDArticleVersion.version == n).first())
    if v is None:
        raise HTTPException(status_code=404, detail="That version does not exist.")
    return v


_FIELD_LABEL = {"title": "Title", "category_name": "Category", "visibility": "Visibility", "status": "Status"}


def diff(db: Session, tid, a: HDArticle, n_from: int, n_to: int) -> dict:
    """What changed from one version to another: the changed fields, and the content as lines (plain text, so a
    reader sees words, not markup) marked same / added / removed."""
    x, y = get_version(db, tid, a, n_from), get_version(db, tid, a, n_to)
    fields = [{"field": label, "before": getattr(x, k), "after": getattr(y, k)}
              for k, label in _FIELD_LABEL.items() if getattr(x, k) != getattr(y, k)]
    old = html_to_text(x.content or "").splitlines()
    new = html_to_text(y.content or "").splitlines()
    ops = {"  ": "same", "+ ": "added", "- ": "removed"}
    lines = [{"op": ops[ln[:2]], "text": ln[2:]} for ln in difflib.ndiff(old, new) if ln[:2] in ops]
    return {"from": _meta(x), "to": _meta(y), "fields": fields, "lines": lines[:DIFF_MAX_LINES],
            "truncated": len(lines) > DIFF_MAX_LINES}


# ─── controlled documents ───────────────────────────────────────────────────
def is_controlled(db: Session, a: HDArticle) -> bool:
    if a.controlled:
        return True
    if a.category_id is None:
        return False
    return bool(db.query(HDArticleCategory.controlled).filter(HDArticleCategory.id == a.category_id).scalar())


def guard(db: Session, a: HDArticle, before: Optional[dict], approved: bool = False) -> None:
    """A save of a controlled article that would publish (or change a published one) needs the reviewer's approval:
    409. Any other change withdraws a pending submission (the reviewer must see what is published)."""
    if approved or not is_controlled(db, a):
        return
    changed = not _same(snapshot(a), before)
    if changed and a.status == "Published":
        raise HTTPException(status_code=409, detail=CONTROLLED_MSG)
    if changed and a.review_state in (PENDING, APPROVED):
        a.review_state = None


def due_for_review(a: HDArticle, controlled: bool, today: Optional[date] = None) -> bool:
    """The KB page's "Due for review" filter: a controlled article waiting for its reviewer or past its review date."""
    if not controlled:
        return False
    return a.review_state == PENDING or (a.review_due is not None and a.review_due <= (today or date.today()))


def state(db: Session, a: HDArticle) -> dict:
    """The governance block of the agent article read."""
    tid = a.tenant_id
    controlled = is_controlled(db, a)
    last = _latest(db, tid, a.id)
    return {"controlled": controlled, "controlled_by_category": controlled and not a.controlled,
            "owner": a.owner or (a.author if controlled else None), "reviewer": a.reviewer,
            "review_due": a.review_due.isoformat() if a.review_due else None,
            "review_state": a.review_state, "review_comment": a.review_comment,
            "reviewed_by": a.reviewed_by, "reviewed_at": iso(a.reviewed_at),
            "due_for_review": due_for_review(a, controlled), "version": last.version if last else None}


def _user_email(db: Session, email: Optional[str], what: str) -> Optional[str]:
    """A person named on an article must be a user of this tenant; stored as their account's email."""
    e = (email or "").strip().lower()
    if not e:
        return None
    found = db.query(GRCUser.email).filter(func.lower(GRCUser.email) == e).scalar()
    if not found:
        raise HTTPException(status_code=400, detail=f"The {what} must be a user of this workspace.")
    return found


def _article(db: Session, tid, name: str) -> HDArticle:
    a = kb._get_article(db, tid, name)
    if a is None:
        raise HTTPException(status_code=404, detail="not found")
    return a


# ─── routes ─────────────────────────────────────────────────────────────────
@router.get("/articles/{name}/versions")
def r_versions(name: str, db: Session = Depends(get_db), _: bool = Depends(require_kb_view)):
    tid = tenant_id(db)
    return {"versions": list_versions(db, tid, _article(db, tid, name))}


@router.get("/articles/{name}/versions/diff")
def r_diff(name: str, a: int, b: int, db: Session = Depends(get_db), _: bool = Depends(require_kb_view)):
    tid = tenant_id(db)
    return diff(db, tid, _article(db, tid, name), a, b)


@router.get("/articles/{name}/versions/{version}")
def r_version(name: str, version: int, db: Session = Depends(get_db), _: bool = Depends(require_kb_view)):
    tid = tenant_id(db)
    v = get_version(db, tid, _article(db, tid, name), version)
    return {**_meta(v), "content": v.content}


@router.post("/articles/{name}/versions/{version}/restore")
def r_restore(name: str, version: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
              _: bool = Depends(require_kb_author)):
    """Copy an old version back as a new version. A controlled article comes back as a draft for review."""
    tid = tenant_id(db)
    a = _article(db, tid, name)
    v = get_version(db, tid, a, version)
    payload = {"title": v.title, "content": v.content, "visibility": v.visibility}
    if v.category_id is not None and kb._get_category(db, tid, str(v.category_id)) is not None:
        payload["category_id"] = v.category_id  # a since-deleted category is not brought back
    if is_controlled(db, a):
        payload["status"] = "Draft"
    kb.update_article(db, tid, name, user.email, payload, note=f"Restored from version {version}")  # commits
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="kb.version.restore", entity="article",
             entity_id=a.id, after={"restored_version": version, "status": a.status})
    db.commit()
    return {"ok": True, "version": _latest(db, tid, a.id).version, "status": a.status}


class GovernanceBody(BaseModel):
    controlled: bool
    owner: Optional[str] = Field(None, max_length=255)
    reviewer: Optional[str] = Field(None, max_length=255)
    review_due: Optional[date] = None


@router.put("/articles/{name}/governance")
def r_governance(name: str, body: GovernanceBody, db: Session = Depends(get_db),
                 user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    a = _article(db, tid, name)
    before = {"controlled": bool(a.controlled), "owner": a.owner, "reviewer": a.reviewer,
              "review_due": a.review_due.isoformat() if a.review_due else None}
    a.controlled = body.controlled
    a.owner = _user_email(db, body.owner, "owner")
    a.reviewer = _user_email(db, body.reviewer, "reviewer")
    a.review_due = body.review_due
    after = {"controlled": a.controlled, "owner": a.owner, "reviewer": a.reviewer,
             "review_due": a.review_due.isoformat() if a.review_due else None}
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="kb.governance", entity="article", entity_id=a.id,
             before=before, after=after)
    db.commit()
    return state(db, a)


class ControlledBody(BaseModel):
    controlled: bool


@router.put("/kb/categories/{name}/controlled")
def r_category_controlled(name: str, body: ControlledBody, db: Session = Depends(get_db),
                          user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    c = kb._get_category(db, tid, name)
    if c is None:
        raise HTTPException(status_code=404, detail="not found")
    was, c.controlled = bool(c.controlled), body.controlled
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="kb.category_controlled", entity="kb_category",
             entity_id=c.id, before={"controlled": was}, after={"controlled": body.controlled})
    db.commit()
    return {"ok": True, "controlled": body.controlled}


class SubmitBody(BaseModel):
    reviewer: Optional[str] = Field(None, max_length=255)


@router.post("/articles/{name}/review/submit")
def r_submit(name: str, body: SubmitBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
             _: bool = Depends(require_kb_author)):
    tid = tenant_id(db)
    a = _article(db, tid, name)
    if not is_controlled(db, a):
        raise HTTPException(status_code=400, detail="Only a controlled document goes through review.")
    if a.status == "Published":
        raise HTTPException(status_code=400, detail="This version is already published.")
    if not (a.content or "").strip():
        raise HTTPException(status_code=400, detail="Write the article before submitting it.")
    reviewer = _user_email(db, body.reviewer, "reviewer") or a.reviewer
    if not reviewer:
        raise HTTPException(status_code=400, detail="Name a reviewer.")
    if reviewer.lower() == (user.email or "").lower():
        raise HTTPException(status_code=400, detail="Name someone else: you can't review your own submission.")
    kb.update_article(db, tid, name, user.email, {})  # an article from before history gets its version 1 now
    a.reviewer, a.review_state, a.review_comment = reviewer, PENDING, None
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="kb.review.submit", entity="article", entity_id=a.id,
             after={"reviewer": reviewer, "version": _latest(db, tid, a.id).version})
    db.commit()
    return state(db, a)


class DecideBody(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = Field("", max_length=2000)
    next_review_due: Optional[date] = None


@router.post("/articles/{name}/review/decide")
def r_decide(name: str, body: DecideBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
             _: bool = Depends(require_kb_view)):
    """Only the named reviewer decides, and never on a version they wrote."""
    tid = tenant_id(db)
    a = _article(db, tid, name)
    if a.review_state != PENDING:
        raise HTTPException(status_code=400, detail="Nothing is waiting for review on this article.")
    me = (user.email or "").lower()
    if me != (a.reviewer or "").lower():
        raise HTTPException(status_code=403, detail="Only the named reviewer can approve or reject this article.")
    last = _latest(db, tid, a.id)
    if last is not None and (last.author or "").lower() == me:
        raise HTTPException(status_code=403, detail="You wrote this version, so another reviewer must decide.")
    comment = body.comment.strip()
    if body.decision == "reject" and not comment:
        raise HTTPException(status_code=400, detail="Say why it is rejected.")
    if body.decision == "approve":
        kb.update_article(db, tid, name, user.email, {"status": "Published"}, approved=True,
                          note=f"Approved by {user.email}")  # commits
        a.review_due = body.next_review_due or date.today() + timedelta(days=REVIEW_CYCLE_DAYS)
    a.review_state = APPROVED if body.decision == "approve" else REJECTED
    a.review_comment, a.reviewed_by, a.reviewed_at = comment or None, user.email, datetime.utcnow()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action=f"kb.review.{body.decision}", entity="article",
             entity_id=a.id, after={"version": _latest(db, tid, a.id).version, "comment": comment[:500],
                                    "portal": a.status == "Published" and a.visibility != INTERNAL})
    db.commit()
    return state(db, a)
