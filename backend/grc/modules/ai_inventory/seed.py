"""Help Desk "Request an AI tool" and the AI report: the seeded data (F11, F12).

  category       "AI & Data"                        grc_hd_service_category
  request item   REQ-AI-TOOL "Request an AI tool"   grc_hd_request_item, approval_required, approver ROLE-SEC
  its form       tool name, vendor, purpose, data classes handled, users / team   grc_hd_custom_field
  approval chain "AI tool approval": one security stage, service requests in "AI & Data"
  workflow       built-in (system_key ai_tool_request): ticket.approval_decided in "AI & Data"
                 -> ai_inventory.set_status(ticket_id, decision); the tool comes from the ticket's answer
  saved report   "AI usage & exposure" (shared): dataset ai_usage_exposure, exposed or not reviewed

Plain data through the Help Desk's, Workflows' and Reporting's own tables; no Help Desk code changes.
Idempotent: category by name, item by code, chain by name, workflow by system_key, report by slug;
the form is added only to an item created just now (the itsm_seed._ensure_service_catalog /
custom_fields.seed_example_form precedent), so an admin's edits stay.
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from grc.models import HDApprovalChain, HDCustomField, HDRequestItem, HDServiceCategory

logger = logging.getLogger(__name__)

CATEGORY = "AI & Data"
ITEM_CODE = "REQ-AI-TOOL"
ITEM_NAME = "Request an AI tool"
CHAIN_NAME = "AI tool approval"
SECURITY_ROLE = "ROLE-SEC"  # Governance > Roles code; with nobody mapped, the approval falls back to the HD admins
TOOL_QUESTION = "Tool name"  # the answer ai_inventory.set_status reads (until F16 makes it an 'aitool' question)

FORM = [  # label, type, options, required, help text
    (TOOL_QUESTION, "text", None, True, "The AI tool, app, model server or extension, e.g. Ollama, ChatGPT, Cursor."),
    ("Vendor", "text", None, False, "Who makes it, e.g. OpenAI, Anthropic, Microsoft, open source."),
    ("Purpose", "textarea", None, True, "What you will use it for."),
    ("Data classes it will handle", "multiselect",
     ["Public", "Internal", "Confidential", "Restricted", "Personal data", "Customer data", "Source code",
      "Credentials or secrets"], True, "Everything you might paste into it or let it read."),
    ("Users or team", "textarea", None, False, "Who will use it: names or the team."),
]

WF_SYSTEM_KEY = "ai_tool_request"
WF_NAME = "AI tool requests: record the decision"
WF_GRAPH = {
    "nodes": [
        {"id": "trigger", "type": "trigger", "label": "AI tool request decided", "config": {},
         "position": {"x": 0, "y": 0}},
        {"id": "set", "type": "action", "label": "Record the approval in Inventory > AI",
         "config": {"action": "ai_inventory.set_status",
                    "params": {"ticket_id": "{{payload.ticket_id}}", "status": "{{payload.decision}}"}},
         "position": {"x": 0, "y": 120}},
    ],
    "edges": [{"source": "trigger", "target": "set", "label": ""}],
}
WF_FILTER = {"match": "all", "rules": [{"field": "request_category", "op": "eq", "value": CATEGORY}]}

REPORT_SLUG = "ai-usage-exposure"
REPORT_NAME = "AI usage & exposure"
REPORT_DATASET = "ai_usage_exposure"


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
                                   "the decision is recorded against the tool in Inventory > AI.",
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


def _workflow(db: Session, tid: int) -> bool:
    """The built-in write-back workflow (created, or upgraded to the current graph). True when created."""
    from grc.modules.workflows.models import WfWorkflow
    wf = db.query(WfWorkflow).filter(WfWorkflow.tenant_id == tid, WfWorkflow.system_key == WF_SYSTEM_KEY).first()
    if wf is None:
        db.add(WfWorkflow(tenant_id=tid, name=WF_NAME, system_key=WF_SYSTEM_KEY, enabled=True,
                          trigger_type="event", trigger_event="ticket.approval_decided", trigger_filter=WF_FILTER,
                          graph=WF_GRAPH,
                          description="Built-in: when a 'Request an AI tool' ticket is approved or rejected, record "
                                      "the decision against the tool in Inventory > AI. A tool name the AI catalogue "
                                      "can't match changes nothing and leaves an internal note on the ticket."))
        return True
    if wf.graph != WF_GRAPH or wf.trigger_filter != WF_FILTER:
        wf.graph, wf.trigger_filter = WF_GRAPH, WF_FILTER
        wf.version = (wf.version or 1) + 1
    return False


def _report(db: Session, tid: int) -> bool:
    """The shared saved report, readable by everyone who may see AI Inventory reports. True when created."""
    from grc.models import ReportDefinition
    from grc.routers.reporting_router import SERVER_DATASETS, _ensure_report_table
    _ensure_report_table(db)  # tenant DBs older than the saved-reports table
    if db.query(ReportDefinition.id).filter(ReportDefinition.slug == REPORT_SLUG,
                                            ReportDefinition.created_by.is_(None)).first():
        return False
    db.add(ReportDefinition(tenant_id=tid, slug=REPORT_SLUG, name=REPORT_NAME, dataset=REPORT_DATASET,
                            is_shared=True, created_by=None,
                            spec={"columns": list(SERVER_DATASETS[REPORT_DATASET].fields), "filters": [],
                                  "logic": "AND", "format": "xlsx", "asset_ids": [], "asset_categories": []}))
    return True


def seed_ai_request(db: Session, tid: int) -> dict:
    """Seed the "Request an AI tool" item, its write-back workflow and the AI report for one tenant.
    Safe to run on every boot."""
    cat = _category(db, tid)
    ri, created = _item(db, tid, cat)
    if created:
        _form(db, tid, ri.id)
    chain = _chain(db, tid)
    workflow = _workflow(db, tid)
    report = _report(db, tid)
    db.commit()
    return {"request_item_id": ri.id, "item_created": created, "chain_created": chain,
            "workflow_created": workflow, "report_created": report}
