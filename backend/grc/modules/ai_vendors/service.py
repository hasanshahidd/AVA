"""AI vendors (plan gap 4): seeded from local AI data, edited, assessed with the AI vendor questionnaire, and linked
to the AI tools found on PCs, the gateway's AI accounts and the Help Desk contracts. Never commits.

The vendor itself is a grc_vendors row (reused, matched by name when the bank already has it); AiVendorProfile adds
the AI facts. CAIVA's own model and the organisation's own AI accounts are listed apart, never in one list."""
from __future__ import annotations

import logging
import secrets
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from grc.models import Vendor, VendorAssessment, VendorQuestionnaireResponse, VendorQuestionnaireTemplate

from . import questionnaire as qn
from .models import AiVendorProfile

logger = logging.getLogger(__name__)

# Always listed: the big AI vendors a bank meets, used or not yet.
CORE = ("OpenAI", "Microsoft", "Anthropic", "Google", "Mistral AI")
# Gateway account provider -> the vendor behind it. Self-hosted servers (Ollama, any OpenAI-compatible server,
# Hugging Face TGI) run on the bank's own machines: no vendor gets the data.
GATEWAY_VENDOR = {"openai": "OpenAI", "azure_openai": "Microsoft", "anthropic": "Anthropic", "gemini": "Google",
                  "mistral": "Mistral AI", "xai": "xAI"}
DEFAULT_REVIEW_DAYS = 365
DUE_SOON_DAYS = 30
TRAINS = ("no", "opt_out", "yes", "unknown")
CONTRACT = ("none", "in_progress", "signed", "ended")
DPA = ("none", "requested", "signed")
RATINGS = ("low", "medium", "high", "critical")


def _norm(name: Any) -> str:
    from grc.modules.ai_inventory.service import supplier_norm
    return supplier_norm(name)


def _today() -> date:
    return datetime.utcnow().date()


# ─── what local data says ────────────────────────────────────────────────────

def tools_by_provider(db: Session, tid: int) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """{provider: {catalogue key: {key, name, category, pcs}}} for AI tools found on PCs that send data to a vendor
    (cloud or hybrid; never local-only tools or the "various" family)."""
    from grc.modules.ai_inventory.catalogue import CATEGORIES, entry
    from grc.modules.ai_inventory.service import hosts_with_ai
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for host in hosts_with_ai(db, tid):
        for it in host.platform_properties.get("ai_items") or []:
            e = entry(it.get("key")) if isinstance(it, dict) and it.get("status") != "removed" else None
            if not e or e["deployment"] == "local" or e["provider"] == "various":
                continue
            row = out.setdefault(e["provider"], {}).setdefault(e["key"], {
                "key": e["key"], "name": e["name"], "category": CATEGORIES.get(e["category"], e["category"]), "pcs": 0})
            row["pcs"] += 1
    return out


def accounts_by_provider(db: Session, tid: int) -> Dict[str, List[Dict[str, Any]]]:
    """{provider: [account]} for the AI accounts the gateway and LLM evaluations use. kind "caiva" = CAIVA's own
    model (CAIVA's key and bill), "own" = one of the organisation's own accounts (its key, its bill)."""
    from grc.modules.ai_models.adapters import PROVIDERS
    from grc.modules.ai_models.models import CAIVA_SOURCE, AiModelConnection
    out: Dict[str, List[Dict[str, Any]]] = {}
    for c in db.query(AiModelConnection).filter(AiModelConnection.tenant_id == tid).order_by(AiModelConnection.name):
        p = GATEWAY_VENDOR.get(c.provider)
        if p:
            out.setdefault(p, []).append({"id": c.id, "name": c.name, "service": PROVIDERS.get(c.provider, c.provider),
                                          "kind": "caiva" if c.source == CAIVA_SOURCE else "own",
                                          "models": list(c.models or [])})
    return out


def contracts_for(db: Session, tid: int, provider: Optional[str]) -> List[Dict[str, Any]]:
    """Help Desk contracts whose supplier is this vendor (same matching as the AI register's contracts)."""
    from grc.modules.ai_inventory.catalogue import ENTRIES
    from grc.modules.ai_inventory.service import contracts_for_provider
    key = next((e["key"] for e in ENTRIES if provider and e["provider"] == provider), None)
    if key is None:
        return []
    try:
        return contracts_for_provider(db, tid, key)
    except Exception:  # noqa: BLE001 - contracts are extra context: the vendor still shows without them
        logger.exception("AI vendors: could not read the Help Desk contracts")
        db.rollback()
        return []


def systems_for(db: Session, tid: int, vendor: Vendor, provider: Optional[str] = None) -> Optional[List[Dict[str, Any]]]:
    """AI systems (AI Systems register) whose vendor is this one, by name or catalogue provider. None = register unreadable."""
    try:
        from grc.modules.ai_systems.models import AiSystem
        with db.begin_nested():
            rows = db.query(AiSystem.id, AiSystem.name, AiSystem.vendor, AiSystem.stage).filter(
                AiSystem.tenant_id == tid, AiSystem.vendor.isnot(None)).order_by(AiSystem.name).all()
    except Exception:  # noqa: BLE001 - the vendor page must open even if the systems register can't be read
        logger.warning("AI vendors: AI systems not read", exc_info=True)
        return None
    names = {n for n in (_norm(vendor.name), _norm(provider)) if n}
    return [{"id": i, "name": n, "stage": st} for i, n, ven, st in rows if _norm(ven) in names]


# ─── seeding ─────────────────────────────────────────────────────────────────

def _profiles(db: Session, tid: int) -> List[AiVendorProfile]:
    return db.query(AiVendorProfile).filter(AiVendorProfile.tenant_id == tid).all()


def _attach(db: Session, tid: int, provider: Optional[str], name: str, website: Optional[str] = None) -> AiVendorProfile:
    """The AI profile of vendor `name`: the bank's existing grc_vendors row of that name when there is one."""
    norm = _norm(name)
    taken = {p.vendor_id for p in _profiles(db, tid)}
    v = next((v for v in db.query(Vendor).filter(Vendor.tenant_id == tid, Vendor.deleted_at.is_(None)).all()
              if _norm(v.name) == norm and v.id not in taken), None)
    if v is None:
        v = Vendor(tenant_id=tid, name=name, vendor_type="AI provider", website=website, tier="medium", status="active",
                   lifecycle_stage="monitoring", reassessment_cadence_days=DEFAULT_REVIEW_DAYS,
                   services_provided=["AI"], geographic_locations=[], data_types_accessed=[])
        db.add(v)
        db.flush()
    prof = AiVendorProfile(tenant_id=tid, vendor_id=v.id, provider=provider, certifications=[])
    db.add(prof)
    db.flush()
    return prof


def seed(db: Session, tid: int, tools=None, accounts=None) -> int:
    """Add the AI vendors local data shows (core vendors, tools found on PCs, gateway accounts) that the tenant does
    not have yet. A removed vendor's profile stays, so it is not added again. Returns how many were added.
    shortcut: two first page loads at the same instant could both add a vendor; add a per-provider lock if seen."""
    tools = tools_by_provider(db, tid) if tools is None else tools
    accounts = accounts_by_provider(db, tid) if accounts is None else accounts
    have = {p.provider for p in _profiles(db, tid) if p.provider}
    wanted = [p for p in dict.fromkeys([*CORE, *sorted(tools), *sorted(accounts)]) if p not in have]
    for p in wanted:
        _attach(db, tid, p, p)
    return len(wanted)


def ensure_template(db: Session, tid: int) -> VendorQuestionnaireTemplate:
    t = (db.query(VendorQuestionnaireTemplate)
         .filter(VendorQuestionnaireTemplate.tenant_id == tid, VendorQuestionnaireTemplate.category == "ai",
                 VendorQuestionnaireTemplate.name == qn.TEMPLATE_NAME).first())
    if t is None:
        t = VendorQuestionnaireTemplate(tenant_id=tid, name=qn.TEMPLATE_NAME, category="ai",
                                        description="Short questionnaire for vendors whose AI services we use.",
                                        questions=qn.QUESTIONS)
        db.add(t)
        db.flush()
    return t


# ─── reading ─────────────────────────────────────────────────────────────────

def listed(db: Session, tid: int) -> List[tuple]:
    """(profile, vendor) for every AI vendor not removed, by name."""
    rows = (db.query(AiVendorProfile, Vendor).join(Vendor, Vendor.id == AiVendorProfile.vendor_id)
            .filter(AiVendorProfile.tenant_id == tid, Vendor.deleted_at.is_(None)).all())
    return sorted(rows, key=lambda r: r[1].name.lower())


def one(db: Session, tid: int, profile_id: int) -> Optional[tuple]:
    return next(((p, v) for p, v in listed(db, tid) if p.id == profile_id), None)


def _d(x) -> Optional[str]:
    return x.isoformat() if x else None


def dpa_current(p: AiVendorProfile, today: Optional[date] = None) -> bool:
    return p.dpa_status == "signed" and (p.dpa_expires_on is None or p.dpa_expires_on >= (today or _today()))


def review_state(v: Vendor, today: Optional[date] = None) -> str:
    """never (no review date) | overdue | due_soon (within 30 days) | ok."""
    if v.next_reassessment_date is None:
        return "never"
    left = (v.next_reassessment_date.date() - (today or _today())).days
    return "overdue" if left < 0 else "due_soon" if left <= DUE_SOON_DAYS else "ok"


def view(p: AiVendorProfile, v: Vendor, tools=None, accounts=None, today: Optional[date] = None) -> Dict[str, Any]:
    tl = list(((tools or {}).get(p.provider) or {}).values())
    ac = (accounts or {}).get(p.provider) or []
    state = review_state(v, today)
    return {
        "id": p.id, "vendor_id": v.id, "name": v.name, "provider": p.provider, "website": v.website,
        "description": v.description, "notes": v.notes,
        "data_location": list(v.geographic_locations or []), "trains_on_data": p.trains_on_data,
        "contract": {"status": p.contract_status, "start": _d(v.contract_start_date and v.contract_start_date.date()),
                     "end": _d(v.contract_end_date and v.contract_end_date.date())},
        "dpa": {"status": p.dpa_status, "signed_on": _d(p.dpa_signed_on), "expires_on": _d(p.dpa_expires_on),
                "current": dpa_current(p, today)},
        "certifications": list(p.certifications or []), "risk_rating": v.risk_rating, "risk_score": v.inherent_risk_score,
        "review": {"next": _d(v.next_reassessment_date and v.next_reassessment_date.date()), "state": state,
                   "every_days": v.reassessment_cadence_days or DEFAULT_REVIEW_DAYS, "last": _d(p.last_reviewed_at)},
        "ready": state in ("ok", "due_soon") and dpa_current(p, today),
        "used_by": {"tools": len(tl), "pcs": sum(t["pcs"] for t in tl),
                    "caiva_accounts": sum(a["kind"] == "caiva" for a in ac), "own_accounts": sum(a["kind"] == "own" for a in ac)},
    }


def detail(db: Session, tid: int, p: AiVendorProfile, v: Vendor) -> Dict[str, Any]:
    tools, accounts = tools_by_provider(db, tid), accounts_by_provider(db, tid)
    out = view(p, v, tools, accounts)
    ac = accounts.get(p.provider) or []
    history = (db.query(VendorAssessment).filter(VendorAssessment.tenant_id == tid, VendorAssessment.vendor_id == v.id,
                                                 VendorAssessment.assessment_type == "ai_vendor")
               .order_by(VendorAssessment.id.desc()).limit(20).all())
    last = history[0] if history else None
    answers = {}
    if last is not None:
        resp = (db.query(VendorQuestionnaireResponse).filter(VendorQuestionnaireResponse.assessment_id == last.id)
                .order_by(VendorQuestionnaireResponse.id.desc()).first())
        answers = dict(resp.responses or {}) if resp else {}
    systems = systems_for(db, tid, v, p.provider)
    out.update({
        "tools": sorted((tools.get(p.provider) or {}).values(), key=lambda t: (-t["pcs"], t["name"])),
        "accounts": {"caiva": [a for a in ac if a["kind"] == "caiva"], "own": [a for a in ac if a["kind"] == "own"]},
        "contracts": contracts_for(db, tid, p.provider),
        "systems": systems, "systems_available": systems is not None,
        "assessments": [{"id": a.id, "version": a.version_no, "completed_at": _d(a.completed_at), "by": a.assessed_by,
                         "score": a.inherent_score, "rating": a.risk_rating, "findings": len(a.findings or [])}
                        for a in history],
        "answers": answers,
    })
    return out


def summary(db: Session, tid: int, today: Optional[date] = None) -> Dict[str, Any]:
    """Counts for the compliance evidence (gap 1) and the AI Overview. Read only: no seeding."""
    rows = listed(db, tid)
    vs = [view(p, v, today=today) for p, v in rows]
    return {"total": len(vs), "ready": sum(x["ready"] for x in vs),
            "review_overdue": sum(x["review"]["state"] == "overdue" for x in vs),
            "never_reviewed": sum(x["review"]["state"] == "never" for x in vs),
            "without_dpa": sum(not x["dpa"]["current"] for x in vs),
            "high_risk": sum(x["risk_rating"] in ("high", "critical") for x in vs)}


def with_current_review_and_dpa(db: Session, tid: int, today: Optional[date] = None) -> List[Dict[str, Any]]:
    """For the compliance agent: the AI vendors whose review is not overdue and whose DPA is signed and in date."""
    return [{"id": x["id"], "name": x["name"], "next_review": x["review"]["next"], "dpa_expires_on": x["dpa"]["expires_on"]}
            for x in (view(p, v, today=today) for p, v in listed(db, tid)) if x["ready"]]


# ─── changing ────────────────────────────────────────────────────────────────

def _dt(d: Optional[date]) -> Optional[datetime]:
    return datetime(d.year, d.month, d.day) if d else None


def update(p: AiVendorProfile, v: Vendor, f: Dict[str, Any]) -> None:
    """Apply the fields given (already validated by the router)."""
    simple_v = {"name": "name", "website": "website", "description": "description", "notes": "notes",
                "data_location": "geographic_locations", "risk_rating": "risk_rating",
                "review_every_days": "reassessment_cadence_days"}
    for k, col in simple_v.items():
        if k in f:
            setattr(v, col, f[k])
    for k in ("trains_on_data", "contract_status", "dpa_status", "dpa_signed_on", "dpa_expires_on", "certifications",
              "provider"):
        if k in f:
            setattr(p, k, f[k])
    if "contract_start" in f:
        v.contract_start_date = _dt(f["contract_start"])
    if "contract_end" in f:
        v.contract_end_date = _dt(f["contract_end"])
    if "next_review" in f:
        v.next_reassessment_date = _dt(f["next_review"])
    p.updated_at = datetime.utcnow()


def date_order_problem(p: AiVendorProfile, v: Vendor) -> Optional[str]:
    """The saved dates in the wrong order, as a message; None when they are fine."""
    if v.contract_start_date and v.contract_end_date and v.contract_end_date < v.contract_start_date:
        return "The contract ends before it starts."
    if p.dpa_signed_on and p.dpa_expires_on and p.dpa_expires_on < p.dpa_signed_on:
        return "The DPA expires before it was signed."
    return None


def assess(db: Session, tid: int, p: AiVendorProfile, v: Vendor, answers: Dict[str, Dict[str, Any]], user) -> VendorAssessment:
    """Record a completed AI vendor questionnaire: a new assessment version (the last one is kept as superseded),
    the vendor's risk rating, and the review: done now, next one after the vendor's review interval."""
    t = ensure_template(db, tid)
    res = qn.score(answers)
    now = datetime.utcnow()
    prev = (db.query(VendorAssessment).filter(VendorAssessment.tenant_id == tid, VendorAssessment.vendor_id == v.id,
                                              VendorAssessment.assessment_type == "ai_vendor",
                                              VendorAssessment.lifecycle_status == "active")
            .order_by(VendorAssessment.id.desc()).first())
    a = VendorAssessment(tenant_id=tid, vendor_id=v.id, assessment_type="ai_vendor", template_id=t.id, status="completed",
                         inherent_score=res["score"], risk_rating=res["rating"], findings=res["findings"],
                         recommendations=[], assessed_by=user.id, completed_at=now,
                         version_no=(prev.version_no or 1) + 1 if prev else 1, supersedes_id=prev.id if prev else None,
                         lifecycle_status="active", current_stage="rating", domain_scores={}, team_roster={},
                         gap_analysis=[])
    if prev is not None:
        prev.lifecycle_status = "superseded"
    db.add(a)
    db.flush()
    db.add(VendorQuestionnaireResponse(tenant_id=tid, vendor_id=v.id, assessment_id=a.id, template_id=t.id,
                                       respondent_name=getattr(user, "username", None),
                                       respondent_email=getattr(user, "email", None), responses=answers,
                                       status="submitted", token=secrets.token_urlsafe(24), submitted_at=now))
    v.risk_rating, v.inherent_risk_score = res["rating"], res["score"]
    p.last_reviewed_at, p.last_reviewed_by = now, user.id
    v.next_reassessment_date = now + timedelta(days=v.reassessment_cadence_days or DEFAULT_REVIEW_DAYS)
    return a


def add(db: Session, tid: int, name: str, provider: Optional[str], website: Optional[str]) -> AiVendorProfile:
    return _attach(db, tid, provider, name, website)


def remove(v: Vendor) -> None:
    """Soft-remove (vendors keep their history); the profile stays so seeding does not add it back."""
    v.deleted_at = datetime.utcnow()


def providers() -> List[str]:
    """Names a vendor can stand for: every catalogue provider whose tools send data out, plus gateway vendors."""
    from grc.modules.ai_inventory.catalogue import ENTRIES
    names = {e["provider"] for e in ENTRIES if e["deployment"] != "local" and e["provider"] != "various"}
    return sorted(names | set(GATEWAY_VENDOR.values()), key=str.lower)
