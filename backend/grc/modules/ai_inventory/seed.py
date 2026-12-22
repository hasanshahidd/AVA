"""Help Desk "Request an AI tool" and the AI report: the seeded data (F11, F12), and AI governance on the
live Help Desk modules (F16).

  category       "AI & Data"                        grc_hd_service_category
  request item   REQ-AI-TOOL "Request an AI tool"   grc_hd_request_item, approval_required, approver ROLE-SEC
  its form       tool name ('aitool' picker), vendor, purpose, data classes handled, users / team   grc_hd_custom_field
  approval chain "AI tool approval": one security stage, service requests in "AI & Data" (so both items)
  workflow       built-in (system_key ai_tool_request): ticket.approval_decided in "AI & Data"
                 -> ai_inventory.set_status(ticket_id, decision); the tool comes from the ticket's answer
  saved report   "AI usage & exposure" (shared): dataset ai_usage_exposure, exposed or not reviewed
  F16 (§8.14):
  request item   REQ-AI-USECASE "Register an AI use case" (same category and chain) and its form: purpose, owner,
                 data classes, who is affected, AI tools ('aitool'), known risks yes/no + show-if
  workflow       built-in (system_key ai_usecase_register): approved in "AI & Data"
                 -> ai_inventory.link_usecase(ticket_id): use_cases[] on the matching hosts' AI items
  incident tree  ai, ai/harmful_output, ai/data_leak, ai/unapproved_tool, ai/model_misuse (grc_hd_incident_category)
                 + incident custom fields scoped to it (category_key): AI system, harm type, reportable, deadline

Plain data through the Help Desk's, Workflows' and Reporting's own tables; no Help Desk code changes.
Idempotent: category by name, items by code, chain by name, workflows by system_key, report by slug, incident
categories by key; a form (and the incident fields) is added only to what was created just now (the
itsm_seed._ensure_service_catalog / custom_fields.seed_example_form precedent), so an admin's edits stay.
"""
from __future__ import annotations

import logging

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import HDApprovalChain, HDCustomField, HDRequestItem, HDServiceCategory

logger = logging.getLogger(__name__)

CATEGORY = "AI & Data"
CATEGORY_CODE = "CAT-AI-DATA"
ITEM_CODE = "REQ-AI-TOOL"
ITEM_NAME = "Request an AI tool"
CHAIN_NAME = "AI tool approval"
SECURITY_ROLE = "ROLE-SEC"  # Governance > Roles code; with nobody mapped, the approval falls back to the HD admins
TOOL_QUESTION = "Tool name"  # the answer ai_inventory.set_status reads ('aitool'; older tickets may hold free text)
TOOL_HELP = "Pick the AI tool, app, model server or extension. Not listed? Name it under Purpose."
DATA_CLASSES = ["Public", "Internal", "Confidential", "Restricted", "Personal data", "Customer data", "Source code",
                "Credentials or secrets"]

FORM = [  # label, type, options, required, help text
    (TOOL_QUESTION, "aitool", None, True, TOOL_HELP),
    ("Vendor", "text", None, False, "Who makes it, e.g. OpenAI, Anthropic, Microsoft, open source."),
    ("Purpose", "textarea", None, True, "What you will use it for."),
    ("Data classes it will handle", "multiselect", DATA_CLASSES, True, "Everything you might paste into it or let it read."),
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

# ── F16: "Register an AI use case" ──
USECASE_CODE = "REQ-AI-USECASE"
USECASE_NAME = "Register an AI use case"
USECASE_PURPOSE = "Purpose"
USECASE_FORM = [  # label, type, options, required, help text, show-if (index of an earlier question, equals)
    (USECASE_PURPOSE, "textarea", None, True, "What the AI is used for, and which decisions or outputs it feeds.", None),
    ("Owner", "user", None, True, "The person accountable for this use of AI.", None),
    ("Data classes it will handle", "multiselect", DATA_CLASSES, True, "Everything it will be given or can read.", None),
    ("Who is affected", "select", ["Staff only", "Partners or suppliers", "Customers", "The public"], True,
     "Whose work, data or decisions its outputs reach.", None),
    ("AI tools", "aitool", None, True, "The AI tools this use case relies on.", None),
    ("Are there known risks?", "yesno", None, True, "Harm if it is wrong, biased, leaks data or is misused.", None),
    ("Risks and how they are controlled", "textarea", None, True, None, (5, "Yes")),
]
WF_USECASE_SYSTEM_KEY = "ai_usecase_register"
WF_USECASE_NAME = "AI use cases: link approved use cases to the AI inventory"
WF_USECASE_GRAPH = {
    "nodes": [
        {"id": "trigger", "type": "trigger", "label": "AI request approved", "config": {}, "position": {"x": 0, "y": 0}},
        {"id": "link", "type": "action", "label": "Record the use case on its AI tools in Inventory > AI",
         "config": {"action": "ai_inventory.link_usecase", "params": {"ticket_id": "{{payload.ticket_id}}"}},
         "position": {"x": 0, "y": 120}},
    ],
    "edges": [{"source": "trigger", "target": "link", "label": ""}],
}
WF_USECASE_FILTER = {"match": "all", "rules": [{"field": "request_category", "op": "eq", "value": CATEGORY},
                                               {"field": "decision", "op": "eq", "value": "approved"}]}

# ── F16: AI incidents ──
INCIDENT_ROOT = ("ai", "AI")
INCIDENT_SUBS = [("harmful_output", "Harmful or wrong output"), ("data_leak", "Data leak through AI"),
                 ("unapproved_tool", "Unapproved AI tool"), ("model_misuse", "Model misuse or manipulation")]
INCIDENT_FIELDS = [  # label, type, options, help text (none required: the agent may not know yet)
    ("AI system", "aitool", None, "The AI tool or service involved."),
    ("Harm type", "select", ["Wrong or misleading output", "Biased or unfair output", "Personal data exposed",
                             "Confidential data exposed", "Prompt injection or manipulation", "Other"], None),
    ("Reportable to a regulator", "yesno", None, "Whether it must be reported (data protection, AI or sector rules)."),
    ("Regulator deadline", "date", None, "When the report to the regulator is due."),
]

REPORT_SLUG = "ai-usage-exposure"
REPORT_NAME = "AI usage & exposure"
REPORT_DATASET = "ai_usage_exposure"


def _category(db: Session, tid: int) -> HDServiceCategory:
    q = db.query(HDServiceCategory).filter(HDServiceCategory.tenant_id == tid)
    # by code first: an admin may rename "AI & Data", and the boot heal must not then add a second one
    cat = q.filter(HDServiceCategory.code == CATEGORY_CODE).first() or q.filter(HDServiceCategory.name == CATEGORY).first()
    if cat is None:
        cat = HDServiceCategory(tenant_id=tid, code=CATEGORY_CODE, name=CATEGORY, enabled=True,
                                description="AI tools, models and data services")
        db.add(cat)
        db.flush()
    return cat


_ITEM_TEXT = {
    ITEM_CODE: (ITEM_NAME, "Ask to use an AI tool at work. Security reviews what data it will handle; "
                           "the decision is recorded against the tool in Inventory > AI."),
    USECASE_CODE: (USECASE_NAME, "Register how your team uses AI: what for, who owns it, what data and which tools. "
                                 "Security reviews it; once approved it is recorded on those tools in Inventory > AI."),
}


def _item(db: Session, tid: int, cat: HDServiceCategory, code: str = ITEM_CODE) -> tuple:
    """(item, created_now)."""
    ri = db.query(HDRequestItem).filter(HDRequestItem.tenant_id == tid, HDRequestItem.code == code).first()
    if ri is not None:
        return ri, False
    name, desc = _ITEM_TEXT[code]
    ri = HDRequestItem(tenant_id=tid, code=code, name=name, category_id=cat.id, description=desc,
                       approval_required=True, approver_role=SECURITY_ROLE, enabled=True)
    db.add(ri)
    db.flush()
    return ri, True


def _form(db: Session, tid: int, rid: int, form=None) -> None:
    """Add a form to an item created just now; a show-if (index, equals) names an earlier question."""
    rows = []
    for i, (label, ftype, opts, req, help_text, *rest) in enumerate(form or FORM):
        d = HDCustomField(tenant_id=tid, request_item_id=rid, label=label, field_type=ftype, options=opts,
                          required=req, help_text=help_text, sort_order=i, enabled=True)
        db.add(d)
        rows.append((d, rest[0] if rest else None))
    db.flush()
    for d, show_if in rows:
        if show_if:
            d.show_if = {"field_id": rows[show_if[0]][0].id, "equals": show_if[1]}


def _tool_question_upgrade(db: Session, tid: int, rid: int) -> bool:
    """F16: an existing item's seeded free-text "Tool name" question becomes the AI-tool picker. Answers already on
    tickets stay as they are (the write-back still matches free text). A question an admin changed is left alone."""
    q = (db.query(HDCustomField).filter(HDCustomField.tenant_id == tid, HDCustomField.request_item_id == rid,
                                        HDCustomField.label == TOOL_QUESTION, HDCustomField.field_type == "text")
         .first())
    if q is None:
        return False
    q.field_type, q.help_text = "aitool", TOOL_HELP
    return True


def _incidents(db: Session, tid: int) -> bool:
    """The AI incident category tree and the AI incident fields scoped to it. Upserts on key; a top-level "AI"
    category an import already made is reused (and gets the fields too). True when the tree was created."""
    from grc.models import HDIncidentCategory as C
    key, name = INCIDENT_ROOT
    root = (db.query(C).filter(C.tenant_id == tid, C.key == key).first()
            or db.query(C).filter(C.tenant_id == tid, C.parent_id.is_(None), func.lower(C.name) == name.lower()).first())
    created = root is None
    if created:
        root = C(tenant_id=tid, key=key, name=name, level="category", sort_order=90, enabled=True)
        db.add(root)
        db.flush()
    for i, (sub, label) in enumerate(INCIDENT_SUBS):
        skey = f"{root.key}/{sub}"
        if not db.query(C.id).filter(C.tenant_id == tid, C.key == skey).first():
            db.add(C(tenant_id=tid, key=skey, name=label, level="subcategory", parent_id=root.id, sort_order=i,
                     enabled=True))
    # every AI category gets its fields, a reused one too; keyed by (category, label), so an admin's edits stay
    have = {lbl for (lbl,) in db.query(HDCustomField.label).filter(
        HDCustomField.tenant_id == tid, HDCustomField.request_item_id.is_(None), HDCustomField.category_key == root.key)}
    for i, (label, ftype, opts, help_text) in enumerate(INCIDENT_FIELDS):
        if label not in have:
            db.add(HDCustomField(tenant_id=tid, request_item_id=None, label=label, field_type=ftype, options=opts,
                                 required=False, process="incident", category_key=root.key, help_text=help_text,
                                 sort_order=100 + i, enabled=True))
    return created


def _chain(db: Session, tid: int) -> bool:
    if db.query(HDApprovalChain.id).filter(HDApprovalChain.tenant_id == tid,
                                           HDApprovalChain.name == CHAIN_NAME).first():
        return False
    db.add(HDApprovalChain(tenant_id=tid, name=CHAIN_NAME, process="service_request", request_category=CATEGORY,
                           stages=[{"role_codes": [SECURITY_ROLE], "users": [], "quorum": 1}], enabled=True))
    return True


_WORKFLOWS = {
    WF_SYSTEM_KEY: (WF_NAME, WF_GRAPH, WF_FILTER,
                    "Built-in: when a 'Request an AI tool' ticket is approved or rejected, record the decision against "
                    "the tool in Inventory > AI. A tool name the AI catalogue can't match changes nothing and leaves an "
                    "internal note on the ticket."),
    WF_USECASE_SYSTEM_KEY: (WF_USECASE_NAME, WF_USECASE_GRAPH, WF_USECASE_FILTER,
                            "Built-in: when a 'Register an AI use case' ticket is approved, record the use case (ticket, "
                            "owner, purpose, approval date) on its AI tools on every host in Inventory > AI."),
}


def _workflow(db: Session, tid: int, system_key: str = WF_SYSTEM_KEY) -> bool:
    """A built-in workflow (created, or upgraded to the current graph). True when created."""
    from grc.modules.workflows.models import WfWorkflow
    name, graph, flt, desc = _WORKFLOWS[system_key]
    wf = db.query(WfWorkflow).filter(WfWorkflow.tenant_id == tid, WfWorkflow.system_key == system_key).first()
    if wf is None:
        db.add(WfWorkflow(tenant_id=tid, name=name, system_key=system_key, enabled=True, trigger_type="event",
                          trigger_event="ticket.approval_decided", trigger_filter=flt, graph=graph, description=desc))
        return True
    if wf.graph != graph or wf.trigger_filter != flt:
        wf.graph, wf.trigger_filter = graph, flt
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


def _security_role(db: Session, tid: int) -> bool:
    """Name ROLE-SEC "Security" so the portal's Approval line reads a word, not the code. Routing is unchanged until
    someone maps people to it in Governance > Roles (then team lead, then Administrators)."""
    from grc.models import HDRoleMap
    if db.query(HDRoleMap.id).filter(HDRoleMap.tenant_id == tid, HDRoleMap.code == SECURITY_ROLE).first():
        return False
    db.add(HDRoleMap(tenant_id=tid, code=SECURITY_ROLE, name="Security", rbac_preset=None))
    db.flush()
    return True


def seed_ai_request(db: Session, tid: int) -> dict:
    """Seed the AI request items, their workflows, the AI incident categories and fields, and the AI report for
    one tenant. Safe to run on every boot."""
    cat = _category(db, tid)
    ri, created = _item(db, tid, cat)
    upgraded = False
    if created:
        _form(db, tid, ri.id)
    else:
        upgraded = _tool_question_upgrade(db, tid, ri.id)
    uc, uc_created = _item(db, tid, cat, USECASE_CODE)
    if uc_created:
        _form(db, tid, uc.id, USECASE_FORM)
    chain = _chain(db, tid)
    role = _security_role(db, tid)
    workflow = _workflow(db, tid)
    uc_workflow = _workflow(db, tid, WF_USECASE_SYSTEM_KEY)
    incidents = _incidents(db, tid)
    report = _report(db, tid)
    db.commit()
    return {"request_item_id": ri.id, "item_created": created, "chain_created": chain,
            "workflow_created": workflow, "report_created": report, "tool_question_upgraded": upgraded,
            "usecase_item_id": uc.id, "security_role_created": role, "usecase_created": uc_created, "usecase_workflow_created": uc_workflow,
            "incident_tree_created": incidents}
