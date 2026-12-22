"""AI vendor risk (plan gap 4): the vendor list seeded from local AI data (core vendors, tools found on PCs, gateway
accounts), reuse of an existing grc_vendors row, edits with validation, the AI vendor questionnaire score and the
review date it sets, links (tools, CAIVA's own model apart from own accounts, Help Desk contracts), the summary for
the compliance agent, permissions and audit. SQLite, plus one full-schema Postgres check."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ai-vendors-throwaway")

from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AuditLog, GRCUser, ITAsset, Permission, Role, RolePermission, Tenant, UserRole, Vendor,
                        VendorAssessment, VendorQuestionnaireResponse, VendorQuestionnaireTemplate, get_db)
from grc.modules.ai_models.models import AiModelConnection
from grc.modules.ai_vendors import questionnaire as qn
from grc.modules.ai_vendors import router as vendors_router
from grc.modules.ai_vendors import service
from grc.modules.ai_systems.models import AiSystem
from grc.modules.ai_vendors.models import AiVendorProfile
from grc.routers.admin_router import get_current_tenant_user, get_tenant_db

ADMIN = "admin@bank.local"


@pytest.fixture
def db():
    from grc.modules.contracts.models import Contract
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Role, UserRole, Permission, RolePermission, AuditLog, AiModelConnection, ITAsset, Vendor,
              VendorQuestionnaireTemplate, VendorAssessment, VendorQuestionnaireResponse, AiVendorProfile, Contract, AiSystem):
        m.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email=ADMIN, settings={}))
    s.add_all([GRCUser(id=1, username="admin", email=ADMIN), GRCUser(id=2, username="viewer", email="v@bank.local")])
    s.commit()
    yield s
    s.close()


def client(db, user_id=1) -> TestClient:
    app = FastAPI()
    app.include_router(vendors_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_tenant_user] = lambda: db.get(GRCUser, user_id)
    return TestClient(app)


def viewer(db, perms=("assets:ai_governance:view",)):
    role = Role(tenant_id=1, name="AI reader")
    db.add(role)
    db.flush()
    for code in perms:
        perm = Permission(name=code, resource=code.split(":")[0], action=code.split(":")[-1])
        db.add(perm)
        db.flush()
        db.add(RolePermission(role_id=role.id, permission_id=perm.id))
    db.add(UserRole(user_id=2, role_id=role.id, tenant_id=1))
    db.commit()


def pc(db, name, keys):
    db.add(ITAsset(tenant_id=1, name=name, host_name=name, asset_type="workstation",
                   platform_properties={"ai_items": [{"key": k} for k in keys]}))
    db.commit()


def by_name(rows):
    return {r["name"]: r for r in rows}


# ─── seeding ─────────────────────────────────────────────────────────────────

def test_list_seeds_core_vendors_plus_tools_on_pcs_and_gateway_accounts(db):
    pc(db, "ws01", ["chatgpt", "perplexity", "ollama"])        # ollama is local: no vendor
    pc(db, "ws02", ["chatgpt"])
    db.add(AiModelConnection(tenant_id=1, name="xAI prod", provider="xai", base_url="https://api.x.ai/v1", models=[]))
    db.add(AiModelConnection(tenant_id=1, name="Local", provider="ollama", base_url="http://10.0.0.5:11434/v1", models=[]))
    db.commit()
    r = client(db).get("/ai/vendors")
    assert r.status_code == 200
    names = set(by_name(r.json()["vendors"]))
    assert set(service.CORE) <= names and {"Perplexity AI", "xAI"} <= names
    assert "Ollama" not in names and "various" not in names
    openai = by_name(r.json()["vendors"])["OpenAI"]
    assert openai["used_by"] == {"tools": 1, "pcs": 2, "caiva_accounts": 0, "own_accounts": 0}
    assert by_name(r.json()["vendors"])["xAI"]["used_by"]["own_accounts"] == 1
    # every vendor is a grc_vendors row: the GRC vendor register is reused, not copied
    assert db.query(Vendor).count() == len(names) == db.query(AiVendorProfile).count()
    assert client(db).get("/ai/vendors").json()["vendors"] == r.json()["vendors"]     # idempotent


def test_an_existing_grc_vendor_of_that_name_is_reused(db):
    db.add(Vendor(id=40, tenant_id=1, name="Microsoft Corporation", tier="high"))
    db.commit()
    client(db).get("/ai/vendors")
    ms = db.query(AiVendorProfile).filter_by(provider="Microsoft").one()
    assert ms.vendor_id == 40 and db.query(Vendor).filter(Vendor.name.like("Microsoft%")).count() == 1


def test_a_removed_vendor_is_not_seeded_again(db):
    api = client(db)
    vid = by_name(api.get("/ai/vendors").json()["vendors"])["Mistral AI"]["id"]
    assert api.delete(f"/ai/vendors/{vid}").status_code == 204
    assert "Mistral AI" not in by_name(api.get("/ai/vendors").json()["vendors"])
    assert db.query(Vendor).filter_by(name="Mistral AI").one().deleted_at is not None


# ─── editing ─────────────────────────────────────────────────────────────────

def test_edit_saves_fields_and_review_date_flags_overdue(db):
    api = client(db)
    vid = by_name(api.get("/ai/vendors").json()["vendors"])["Anthropic"]["id"]
    r = api.patch(f"/ai/vendors/{vid}", json={
        "data_location": ["United States", " United States ", "EU"], "trains_on_data": "no",
        "contract_status": "signed", "contract_start": "2026-01-01", "contract_end": "2027-01-01",
        "dpa_status": "signed", "dpa_signed_on": "2026-01-05", "dpa_expires_on": "2027-01-05",
        "certifications": ["ISO/IEC 27001", "SOC 2 Type II"], "risk_rating": "medium",
        "next_review": (date.today() - timedelta(days=1)).isoformat()})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["data_location"] == ["United States", "EU"] and v["trains_on_data"] == "no"
    assert v["contract"] == {"status": "signed", "start": "2026-01-01", "end": "2027-01-01"}
    assert v["dpa"]["status"] == "signed" and v["certifications"] == ["ISO/IEC 27001", "SOC 2 Type II"]
    assert v["review"]["state"] == "overdue" and v["ready"] is False
    assert api.patch(f"/ai/vendors/{vid}", json={"next_review": (date.today() + timedelta(days=90)).isoformat()}).json()["review"]["state"] == "ok"
    audit = db.query(AuditLog).filter(AuditLog.resource_type == "ai_vendor").all()
    assert len(audit) == 2 and all(a.action == "update" for a in audit)


@pytest.mark.parametrize("body,status", [
    ({"trains_on_data": "maybe"}, 422),
    ({"name": ""}, 422),
    ({"contract_start": "2026-05-01", "contract_end": "2026-04-01"}, 422),
    ({"review_every_days": 5}, 422),
    ({"surprise": 1}, 422),
    ({"name": "OpenAI"}, 409),
])
def test_bad_edits_are_refused(db, body, status):
    api = client(db)
    vid = by_name(api.get("/ai/vendors").json()["vendors"])["Google"]["id"]
    assert api.patch(f"/ai/vendors/{vid}", json=body).status_code == status


def test_dates_are_checked_against_the_saved_ones(db):
    api = client(db)
    vid = by_name(api.get("/ai/vendors").json()["vendors"])["Google"]["id"]
    api.patch(f"/ai/vendors/{vid}", json={"dpa_signed_on": "2026-06-01"})
    r = api.patch(f"/ai/vendors/{vid}", json={"dpa_expires_on": "2026-01-01"})
    assert r.status_code == 422 and "DPA" in r.json()["detail"]


def test_add_a_vendor_by_hand_and_refuse_a_duplicate(db):
    api = client(db)
    api.get("/ai/vendors")
    r = api.post("/ai/vendors", json={"name": "Cohere", "website": "https://cohere.com"})
    assert r.status_code == 201 and r.json()["name"] == "Cohere" and r.json()["provider"] is None
    assert api.post("/ai/vendors", json={"name": "openai"}).status_code == 409


# ─── questionnaire ───────────────────────────────────────────────────────────

def test_score_counts_partly_half_and_unknown_in_full():
    all_good = {q["id"]: {"answer": q["good"]} for q in qn.QUESTIONS}
    assert qn.score(all_good) == {"score": 0.0, "rating": "low", "findings": []}
    assert qn.score({})["score"] == 100.0 and qn.score({})["rating"] == "critical"
    total = sum(q["weight"] for q in qn.QUESTIONS)
    half = qn.score({**all_good, "training": {"answer": "partly"}})
    assert half["score"] == round(100 * 1.5 / total, 1) and [f["question"] for f in half["findings"]] == ["training"]
    assert qn.score({**all_good, "training": {"answer": "yes"}})["findings"][0]["answer"] == "yes"   # yes is bad here


def test_clean_refuses_unknown_questions_and_answers():
    with pytest.raises(ValueError):
        qn.clean({"nope": {"answer": "yes"}})
    with pytest.raises(ValueError):
        qn.clean({"training": {"answer": "maybe"}})
    assert qn.clean({"training": {"answer": "no", "note": "  API only  "}}) == {"training": {"answer": "no", "note": "API only"}}


def test_assessment_sets_rating_review_dates_and_keeps_history(db):
    api = client(db)
    vid = by_name(api.get("/ai/vendors").json()["vendors"])["OpenAI"]["id"]
    good = {q["id"]: {"answer": q["good"]} for q in qn.QUESTIONS}
    r = api.post(f"/ai/vendors/{vid}/assessments", json={"answers": {**good, "training": {"answer": "yes", "note": "consumer plan"}}})
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["risk_rating"] == "low" and v["risk_score"] > 0
    assert v["review"]["state"] == "ok" and v["review"]["last"] is not None
    assert v["review"]["next"] == (datetime.utcnow() + timedelta(days=365)).date().isoformat()
    assert v["answers"]["training"] == {"answer": "yes", "note": "consumer plan"}
    r2 = api.post(f"/ai/vendors/{vid}/assessments", json={"answers": {}})
    assert r2.json()["risk_rating"] == "critical" and [a["version"] for a in r2.json()["assessments"]] == [2, 1]
    rows = db.query(VendorAssessment).order_by(VendorAssessment.id).all()
    assert [a.lifecycle_status for a in rows] == ["superseded", "active"] and rows[1].supersedes_id == rows[0].id
    assert db.query(VendorQuestionnaireTemplate).filter_by(category="ai").count() == 1     # one template per tenant
    assert db.query(VendorQuestionnaireResponse).count() == 2
    assert api.post(f"/ai/vendors/{vid}/assessments", json={"answers": {"training": {"answer": "?"}}}).status_code == 422


# ─── links ───────────────────────────────────────────────────────────────────

def test_detail_links_tools_accounts_apart_and_contracts(db):
    from grc.modules.contracts.models import Contract
    pc(db, "ws01", ["chatgpt"])
    db.add_all([
        AiModelConnection(tenant_id=1, name="CAIVA", provider="openai", base_url="https://api.openai.com/v1", source="caiva", models=["gpt-4o-mini"]),
        AiModelConnection(tenant_id=1, name="Our OpenAI", provider="openai", base_url="https://api.openai.com/v1", models=["gpt-4o"]),
        Contract(tenant_id=1, reference="C-1", title="ChatGPT Enterprise", supplier_name="OpenAI, Inc.", status="active"),
        Contract(tenant_id=1, reference="C-2", title="Printers", supplier_name="HP", status="active"),
        AiSystem(tenant_id=1, name="Credit chatbot", vendor="OpenAI Inc.", stage="live"),
        AiSystem(tenant_id=1, name="Fraud model", kind="in_house", vendor=None, stage="testing"),
        AiSystem(tenant_id=1, name="Doc summariser", vendor="Anthropic", stage="planned"),
    ])
    db.commit()
    api = client(db)
    vid = by_name(api.get("/ai/vendors").json()["vendors"])["OpenAI"]["id"]
    d = api.get(f"/ai/vendors/{vid}").json()
    assert [t["key"] for t in d["tools"]] == ["chatgpt"] and d["tools"][0]["pcs"] == 1
    assert [a["name"] for a in d["accounts"]["caiva"]] == ["CAIVA"] and [a["name"] for a in d["accounts"]["own"]] == ["Our OpenAI"]
    assert [c["reference"] for c in d["contracts"]] == ["C-1"]
    assert d["systems"] == [{"id": 1, "name": "Credit chatbot", "stage": "live"}] and d["systems_available"] is True
    assert d["used_by"]["caiva_accounts"] == 1 and d["used_by"]["own_accounts"] == 1


# ─── summary for compliance + permissions ───────────────────────────────────

def test_summary_and_vendors_with_current_review_and_dpa(db):
    api = client(db)
    rows = by_name(api.get("/ai/vendors").json()["vendors"])
    soon = (date.today() + timedelta(days=200)).isoformat()
    api.patch(f"/ai/vendors/{rows['OpenAI']['id']}", json={"next_review": soon, "dpa_status": "signed"})
    api.patch(f"/ai/vendors/{rows['Google']['id']}", json={"next_review": soon, "dpa_status": "signed",
                                                            "dpa_expires_on": (date.today() - timedelta(days=1)).isoformat()})
    api.patch(f"/ai/vendors/{rows['Anthropic']['id']}", json={"next_review": "2020-01-01", "risk_rating": "high"})
    ready = service.with_current_review_and_dpa(db, 1)
    assert [v["name"] for v in ready] == ["OpenAI"]
    s = api.get("/ai/vendors/summary").json()
    assert s["total"] == 5 and s["ready"] == 1 and s["review_overdue"] == 1 and s["never_reviewed"] == 2
    assert s["without_dpa"] == 4 and s["high_risk"] == 1 and s["ready_vendors"][0]["name"] == "OpenAI"


def test_view_reads_and_manage_changes(db):
    viewer(db)
    ro = client(db, user_id=2)
    r = ro.get("/ai/vendors")
    assert r.status_code == 200 and r.json()["can_manage"] is False
    vid = r.json()["vendors"][0]["id"]
    assert ro.get(f"/ai/vendors/{vid}").status_code == 200
    assert ro.patch(f"/ai/vendors/{vid}", json={"notes": "x"}).status_code == 403
    assert ro.post(f"/ai/vendors/{vid}/assessments", json={"answers": {}}).status_code == 403
    assert ro.post("/ai/vendors", json={"name": "X"}).status_code == 403
    assert ro.delete(f"/ai/vendors/{vid}").status_code == 403
    assert client(db).get("/ai/vendors").json()["can_manage"] is True


def test_no_view_permission_no_list(db):
    viewer(db, perms=("assets:asset_inventory:view",))
    assert client(db, user_id=2).get("/ai/vendors").status_code == 403


def test_manage_is_in_the_permission_matrix():
    from grc.permissions import get_all_permissions
    codes = {p["name"] for p in get_all_permissions()}
    assert "assets:ai_governance:manage" in codes


# ─── Postgres: the table builds with the whole schema and seeding works there ─

def test_full_schema_on_postgres_builds_and_seeds():
    from pg_scratch import scratch_session
    with scratch_session(full_schema=True) as s:
        s.add(Tenant(id=1, name="Bank A", slug="bank-a", settings={}))
        s.commit()
        assert service.seed(s, 1) == len(service.CORE)
        s.commit()
        p, v = service.listed(s, 1)[0]
        service.update(p, v, {"certifications": ["ISO/IEC 42001"], "dpa_signed_on": date(2026, 1, 1)})
        s.commit()
        assert service.view(p, v)["certifications"] == ["ISO/IEC 42001"] and service.summary(s, 1)["total"] == 5
