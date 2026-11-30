"""Settings — native conversion of
`helpdesk/helpdesk/doctype/hd_settings/hd_settings.py` + `helpdesk/api/config.py`.

Frappe's HD Settings is an `issingle` doctype (one global row); natively it is one
row per tenant, created on first read with the model's column defaults (which are
the Frappe JSON defaults). Converted:

  * validate()            -> _validate(): auto_close_after_days > 0 (when auto-close
                             is on), feedback status must be Resolved-category,
                             default agent status must be enabled.

SKIPPED (noted, not converted):
  * validate_email_contents — templates are plain text with {{ placeholders }}
    rendered by mail.py; there is no Jinja to validate.
  * get_base_support_rotation / create_base_support_rotation — depends on Frappe
    `Assignment Rule`, which is NOT a converted doctype (base_support_rotation
    stays a plain String column).
  * on_update realtime (frappe.publish_realtime "helpdesk:settings-updated") — no
    realtime bus natively.
  * update_ticket_permissions (guest ticket-creation permission) — Frappe desk
    permission plumbing, out of scope.
  * get_config() (the public branding subset): no screen read it, and its flags
    (prefer KB, comment reactions, setup complete...) drive nothing natively. Removed.

Tenant scope: HDSettings.tenant_id (unique per tenant). Mutations return
{"ok": true}.
"""
from __future__ import annotations


from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...models import GRCUser, HDAgentStatus, HDSettings, HDTicketStatus, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .html_sanitize import sanitize_html  # rte
from .common import require_settings_manage, require_settings_view, tenant_id

router = APIRouter()

# Columns the settings page may write: only settings the engine actually reads.
# The Frappe-era columns nothing reads (default ticket type, update-status-to, support
# rotation, comment reactions, outside-hours banner, brand logo/favicon, setup/persona
# flags, KB search weights...) stay in the table but can no longer be saved to no effect.
_WRITABLE = {
    "default_priority_id", "default_agent_status_id",
    "default_ticket_status_id", "ticket_reopen_status_id",
    "auto_close_status_id", "send_email_feedback_on_status_id",
    "restrict_tickets_by_agent_group", "disable_saved_replies_global_scope",
    "auto_close_tickets", "auto_close_after_days",
    "skip_email_workflow", "enable_email_ticket_feedback",
    "feedback_email_content", "send_acknowledgement_email", "acknowledgement_email_content",
    "enable_reply_email_to_agent", "reply_email_to_agent_content",
    "enable_reply_email_via_agent", "reply_via_agent_email_content",
    "sla_warn1_pct", "sla_warn2_pct", "assignment_strategy",
    "csat_followup_threshold",  # night-a: low-CSAT follow-up (0 = off)
}
ASSIGNMENT_STRATEGIES = ("round_robin", "load_balanced", "skills", "weighted")


class SettingsBody(BaseModel):
    # The settings page posts any subset of _WRITABLE; extras are captured and
    # filtered by key against _WRITABLE in update_settings() (unknown keys ignored).
    model_config = {"extra": "allow"}


# Email-workflow fields served/updated by the dedicated /settings/email endpoints.
# Each template column maps to the mail module's DEFAULT_TEMPLATES key, so the editor
# can show the baked-in default when the override is blank (Frappe parity).
_EMAIL_FLAGS = (
    "skip_email_workflow", "enable_email_ticket_feedback",
    "send_acknowledgement_email", "enable_reply_email_to_agent",
    "enable_reply_email_via_agent", "send_email_feedback_on_status_id",
)
_EMAIL_TEMPLATES = {
    "acknowledgement_email_content": "acknowledgement",
    "reply_email_to_agent_content": "reply_to_agents",
    "reply_via_agent_email_content": "reply_via_agent",
    "feedback_email_content": "share_feedback",
}


class EmailSettingsBody(BaseModel):
    # Any subset of the email flags + template columns; filtered against the set
    # above in update_email_settings (unknown keys ignored).
    model_config = {"extra": "allow"}


def _get_or_create(db: Session, tid: int) -> HDSettings:
    """Frappe `issingle` -> per-tenant singleton; create-on-first-read with the
    model's (Frappe) defaults."""
    s = db.query(HDSettings).filter(HDSettings.tenant_id == tid).first()
    if s is None:
        s = HDSettings(tenant_id=tid)
        db.add(s)
        db.commit()
        db.refresh(s)
    return s


def _validate(db: Session, tid: int, s: HDSettings) -> None:
    # SLA pre-breach warning thresholds (% of the window elapsed): 1 <= 1st < 2nd <= 99
    try:
        s.sla_warn1_pct = int(s.sla_warn1_pct if s.sla_warn1_pct is not None else 75)
        s.sla_warn2_pct = int(s.sla_warn2_pct if s.sla_warn2_pct is not None else 90)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="SLA warning thresholds must be whole numbers")
    if not 1 <= s.sla_warn1_pct < s.sla_warn2_pct <= 99:
        raise HTTPException(status_code=400, detail="SLA warnings: 1st must be below 2nd, both between 1 and 99 %")
    try:  # night-a: a rating of this many stars (of 5) or fewer opens a follow-up; 0 = off
        raw = getattr(s, "csat_followup_threshold", None)
        s.csat_followup_threshold = int(raw if raw is not None else 2)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Low-CSAT threshold must be a whole number")
    if not 0 <= s.csat_followup_threshold <= 4:
        raise HTTPException(status_code=400, detail="Low-CSAT threshold must be between 0 (off) and 4 stars")
    if (s.assignment_strategy or "round_robin") not in ASSIGNMENT_STRATEGIES:
        raise HTTPException(status_code=400, detail="assignment_strategy must be round_robin, load_balanced, skills or weighted")
    # validate_auto_close_days
    if s.auto_close_tickets and (s.auto_close_after_days or 0) <= 0:
        raise HTTPException(status_code=400, detail="Day count for auto closing tickets cannot be negative or zero")
    if s.auto_close_tickets and not s.auto_close_status_id:
        raise HTTPException(status_code=400, detail="Pick the status auto-close looks at (usually Resolved).")
    for col in ("auto_close_status_id", "ticket_reopen_status_id"):
        sid = getattr(s, col)
        if sid and not (db.query(HDTicketStatus.id)
                        .filter(HDTicketStatus.id == sid, HDTicketStatus.tenant_id == tid).first()):
            raise HTTPException(status_code=400, detail="Pick one of this workspace's ticket statuses.")
    # validate_send_feedback_when_ticket_closed
    if s.enable_email_ticket_feedback:
        status = (
            db.query(HDTicketStatus)
            .filter(HDTicketStatus.id == s.send_email_feedback_on_status_id, HDTicketStatus.tenant_id == tid)
            .first()
        )
        if not status or status.category != "Resolved":
            raise HTTPException(status_code=400, detail="The status for sending feedback must be of Resolved category.")
    # validate_default_agent_status
    if s.default_agent_status_id:
        st = (
            db.query(HDAgentStatus)
            .filter(HDAgentStatus.id == s.default_agent_status_id, HDAgentStatus.tenant_id == tid)
            .first()
        )
        if not st or not st.enabled:
            raise HTTPException(status_code=400, detail="The default agent status must be enabled.")


def settings_row(s: HDSettings) -> dict:
    """Full settings for the settings page (every writable column + id)."""
    out = {"name": str(s.id)}
    out.update({k: getattr(s, k) for k in _WRITABLE})
    return out


# ─── endpoints ─────────────────────────────────────────────────────────────
@router.get("/helpdesk/settings")
def get_settings(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return settings_row(_get_or_create(db, tenant_id(db)))


@router.post("/helpdesk/settings")
def update_settings(body: SettingsBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    s = _get_or_create(db, tid)
    data = {k: v for k, v in body.model_dump().items() if k in _WRITABLE}
    before = {k: getattr(s, k) for k in data}
    for k, val in data.items():
        setattr(s, k, val)
    _validate(db, tid, s)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="settings.update", entity="settings",
             entity_id=s.id, before=before, after={k: getattr(s, k) for k in data})
    db.commit()
    return {"ok": True}


@router.get("/helpdesk/settings/email")
def get_email_settings(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    """The email-workflow subset for the Email Settings page: the flags, each
    template's current (possibly null) content, and the baked-in default content so
    the editor can show the fallback when the override is blank."""
    from .mail import DEFAULT_TEMPLATES
    s = _get_or_create(db, tenant_id(db))
    flags = {k: getattr(s, k) for k in _EMAIL_FLAGS}
    templates = {
        col: {"content": getattr(s, col), "default": DEFAULT_TEMPLATES.get(kind, "")}
        for col, kind in _EMAIL_TEMPLATES.items()
    }
    return {"flags": flags, "templates": templates}


@router.post("/helpdesk/settings/email")
def update_email_settings(body: EmailSettingsBody, db: Session = Depends(get_db),
                          user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    s = _get_or_create(db, tid)
    allowed = set(_EMAIL_FLAGS) | set(_EMAIL_TEMPLATES)
    data = {k: v for k, v in body.model_dump().items() if k in allowed}
    changed = sorted(k for k, v in data.items() if getattr(s, k) != v)
    for k, val in data.items():
        if k in _EMAIL_TEMPLATES and isinstance(val, str) and val:
            val = sanitize_html(val, allow_placeholders=True)  # rte: templates are editor HTML
        setattr(s, k, val)
    _validate(db, tid, s)
    # field names only: template bodies are free text
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="settings.email_update", entity="settings",
             entity_id=s.id, after={"changed": ", ".join(changed)})
    db.commit()
    return {"ok": True}

