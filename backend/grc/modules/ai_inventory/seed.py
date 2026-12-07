"""Help Desk "Request an AI tool": the seeded catalogue data (F11).

  category       "AI & Data"                        grc_hd_service_category
  request item   REQ-AI-TOOL "Request an AI tool"   grc_hd_request_item, approval_required, approver ROLE-SEC
  its form       tool name, vendor, purpose, data classes handled, users / team   grc_hd_custom_field
  approval chain "AI tool approval": one security stage, service requests in "AI & Data"

Plain data through the Help Desk's own tables; no Help Desk code changes. Idempotent: the category is
matched by name, the item by code, the chain by name; the form is added only to an item created just now
(the itsm_seed._ensure_service_catalog / custom_fields.seed_example_form precedent), so an admin's edits stay.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from grc.models import HDApprovalChain, HDCustomField, HDRequestItem, HDServiceCategory

CATEGORY = "AI & Data"
ITEM_CODE = "REQ-AI-TOOL"
ITEM_NAME = "Request an AI tool"
CHAIN_NAME = "AI tool approval"
SECURITY_ROLE = "ROLE-SEC"  # Governance > Roles code; with nobody mapped, the approval falls back to the HD admins

FORM = [  # label, type, options, required, help text
    ("Tool name", "text", None, True, "The AI tool, app, model server or extension, e.g. Ollama, ChatGPT, Cursor."),
    ("Vendor", "text", None, False, "Who makes it, e.g. OpenAI, Anthropic, Microsoft, open source."),
    ("Purpose", "textarea", None, True, "What you will use it for."),
    ("Data classes it will handle", "multiselect",
     ["Public", "Internal", "Confidential", "Restricted", "Personal data", "Customer data", "Source code",
      "Credentials or secrets"], True, "Everything you might paste into it or let it read."),
    ("Users or team", "textarea", None, False, "Who will use it: names or the team."),
]


def _category(db: Session, tid: int) -> HDServiceCategory:
    cat = (db.query(HDServiceCategory)
           .filter(HDServiceCategory.tenant_id == tid, HDServiceCategory.name == CATEGORY).first())
    if cat is None:
        cat = HDServiceCategory(tenant_id=tid, code="CAT-AI-DATA", name=CATEGORY, enabled=True,
                                description="AI tools, models and data services")
        db.add(cat)
        db.flush()
    return cat


def _item(db: Session, tid: int, cat: HDServiceCategory) -> tuple:
    """(item, created_now)."""
    ri = db.query(HDRequestItem).filter(HDRequestItem.tenant_id == tid, HDRequestItem.code == ITEM_CODE).first()
    if ri is not None:
        return ri, False
    ri = HDRequestItem(tenant_id=tid, code=ITEM_CODE, name=ITEM_NAME, category_id=cat.id,
                       description="Ask to use an AI tool at work. Security reviews what data it will handle; "
                                   "an approval is recorded against the tool in Inventory > AI.",
                       approval_required=True, approver_role=SECURITY_ROLE, enabled=True)
    db.add(ri)
    db.flush()
    return ri, True


def _form(db: Session, tid: int, rid: int) -> None:
    for i, (label, ftype, opts, req, help_text) in enumerate(FORM):
        db.add(HDCustomField(tenant_id=tid, request_item_id=rid, label=label, field_type=ftype, options=opts,
                             required=req, help_text=help_text, sort_order=i, enabled=True))


def _chain(db: Session, tid: int) -> bool:
    if db.query(HDApprovalChain.id).filter(HDApprovalChain.tenant_id == tid,
                                           HDApprovalChain.name == CHAIN_NAME).first():
        return False
    db.add(HDApprovalChain(tenant_id=tid, name=CHAIN_NAME, process="service_request", request_category=CATEGORY,
                           stages=[{"role_codes": [SECURITY_ROLE], "users": [], "quorum": 1}], enabled=True))
    return True


def seed_ai_request(db: Session, tid: int) -> dict:
    """Seed the "Request an AI tool" catalogue item for one tenant. Safe to run on every boot."""
    cat = _category(db, tid)
    ri, created = _item(db, tid, cat)
    if created:
        _form(db, tid, ri.id)
    chain = _chain(db, tid)
    db.commit()
    return {"request_item_id": ri.id, "item_created": created, "chain_created": chain}
