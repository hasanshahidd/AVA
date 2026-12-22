"""Gap 3: AI systems, AI use cases (the Help Desk "Register an AI use case" tickets) and the AI risk register
(grc_risks). API through a TestClient on SQLite; the full schema once on a scratch Postgres database."""
import io
import os
from datetime import date, timedelta

os.environ.setdefault("SESSION_SECRET", "test-ai-systems-throwaway")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AIRiskAssessmentEntry, AuditLog, GRCUser, HDCustomField, HDRequestItem, HDServiceCategory,
                        HDTicket, ITAsset, Permission, Risk, Role, RolePermission, Tenant, UserRole, Vulnerability,
                        get_db)
from grc.modules.ai_inventory import seed
from grc.modules.ai_inventory.models import AiCriticalityItem
from grc.modules.ai_systems import router as ai_router, summary
from grc.modules.ai_systems.models import AiSystem, AiUseCaseLink
from grc.routers.admin_router import get_current_tenant_user, get_tenant_db

ADMIN = "admin@bank.local"
VIEWER, NOBODY = 2, 3


def _tables():
    from grc.ai_gateway.customer.models import AiGatewayRequest, AiGatewayRoute
    from grc.modules.ai_models.models import AiModelConnection
    return [AiGatewayRequest, Tenant, GRCUser, Role, UserRole, Permission, RolePermission, AuditLog, Risk, Vulnerability, ITAsset,
            HDServiceCategory, HDRequestItem, HDCustomField, HDTicket, AiCriticalityItem, AiGatewayRoute,
            AiModelConnection, AiSystem, AiUseCaseLink, AIRiskAssessmentEntry,
            *{r.mapper.class_ for r in Risk.__mapper__.relationships}]   # deleting a risk cascades to these


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in _tables():
        m.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email=ADMIN, settings={}))
    s.add_all([GRCUser(id=1, username="admin", email=ADMIN, display_name="Ayesha Admin"),
               GRCUser(id=VIEWER, username="viewer", email="v@bank.local", display_name="Vikram Viewer"),
               GRCUser(id=NOBODY, username="nobody", email="n@bank.local")])
    s.flush()
    role = Role(id=1, tenant_id=1, name="AI reader")
    perm = Permission(id=1, name=ai_router.VIEW, resource="assets:ai_governance", action="view")
    s.add_all([role, perm])
    s.flush()
    s.add_all([RolePermission(role_id=1, permission_id=1), UserRole(user_id=VIEWER, role_id=1, tenant_id=1)])
    s.commit()
    yield s
    s.close()


def client(db, user_id=1) -> TestClient:
    app = FastAPI()
    app.include_router(ai_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_tenant_user] = lambda: db.get(GRCUser, user_id)
    return TestClient(app)


def usecase_form(db):
    """The seeded Help Desk "Register an AI use case" item and its form (seed._form, as seed_ai_request does)."""
    cat = seed._category(db, 1)
    item, _ = seed._item(db, 1, cat, seed.USECASE_CODE)
    seed._form(db, 1, item.id, seed.USECASE_FORM)
    db.commit()
    return item, {d.label: str(d.id) for d in db.query(HDCustomField).filter(HDCustomField.request_item_id == item.id)}


def ticket(db, item_id, answers, subject="Chatbot for card queries", approval="approved"):
    import json
    t = HDTicket(tenant_id=1, subject=subject, raised_by="sara@bank.local", request_item_id=item_id,
                 process="service_request", approval_state=approval, custom_fields=json.dumps(answers))
    db.add(t)
    db.commit()
    return t


SYSTEM = {"name": "Credit scoring model", "kind": "in_house", "stage": "live", "purpose": "Scores loan applications",
          "owner_user_id": 1, "model": "XGBoost v3", "vendor": None, "data_classes": ["Customer data", "Personal data"],
          "ai_item_keys": ["ollama"], "gateway_route_ids": [], "criticality_item_id": None}
RISK = {"title": "Model is biased against new-to-bank applicants", "category": "Bias and fairness", "likelihood": 4,
        "impact": 4, "owner_user_id": 1, "mitigation": "Quarterly fairness test", "status": "open"}


def test_system_crud_links_and_validation(db):
    from grc.ai_gateway.customer.models import AiGatewayRoute
    from grc.modules.ai_models.models import AiModelConnection
    db.add_all([AiModelConnection(id=1, tenant_id=1, name="CAIVA", provider="openai", base_url="https://api.openai.com/v1", source="caiva", models=[]),
                AiModelConnection(id=2, tenant_id=1, name="Our OpenAI", provider="openai", base_url="https://api.openai.com/v1", source="manual", models=[])])
    db.add_all([AiGatewayRoute(id=1, tenant_id=1, name="chat", connection_id=1, model="gpt-4o-mini"),
                AiGatewayRoute(id=2, tenant_id=1, name="ours", connection_id=2, model="gpt-4o")])
    db.add(ITAsset(id=9, tenant_id=1, name="ws01", asset_type="server"))
    db.add(AiCriticalityItem(id=5, tenant_id=1, host_asset_id=9, catalogue_key="ollama", name="Ollama on ws01",
                             criticality_level="high", approval_status="approved"))
    db.commit()
    api = client(db)
    r = api.post("/ai-systems/systems", json={**SYSTEM, "gateway_route_ids": [1, 2], "criticality_item_id": 5})
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["owner"] == "Ayesha Admin" and s["ai_items"] == [{"key": "ollama", "name": "Ollama"}]
    assert {(g["name"], g["side"]) for g in s["gateway_routes"]} == {("chat", "caiva"), ("ours", "own")}
    assert s["criticality"]["level"] == "high"
    # the same name (any case), an unknown AI tool, a bad stage, a route of nobody: plain 422s
    assert api.post("/ai-systems/systems", json={**SYSTEM, "name": "CREDIT scoring model"}).status_code == 422
    assert "Unknown AI tool" in api.post("/ai-systems/systems", json={**SYSTEM, "name": "X", "ai_item_keys": ["nope"]}).json()["detail"]
    assert api.post("/ai-systems/systems", json={**SYSTEM, "name": "X", "stage": "shipped"}).status_code == 422
    assert api.post("/ai-systems/systems", json={**SYSTEM, "name": "X", "gateway_route_ids": [99]}).status_code == 422
    assert api.post("/ai-systems/systems", json={**SYSTEM, "name": "X", "owner_user_id": 404}).status_code == 422
    u = api.put(f"/ai-systems/systems/{s['id']}", json={**SYSTEM, "stage": "retired", "gateway_route_ids": []})
    assert u.status_code == 200 and u.json()["stage"] == "retired" and u.json()["gateway_routes"] == []
    assert [x["name"] for x in api.get("/ai-systems/systems").json()["systems"]] == ["Credit scoring model"]
    assert {a.action for a in db.query(AuditLog).all()} >= {"create", "update"}


def test_system_runs_on_exact_machines_with_their_users(db):
    db.add_all([ITAsset(id=7, tenant_id=1, name="SRV-LOAN-01", asset_type="server", ip_address="10.0.0.7",
                        platform_properties={"ai_items": [
                            {"key": "ollama", "name": "Ollama", "users": ["ali.k", "svc_loan"]},
                            {"key": "lm_studio", "name": "LM Studio", "users": ["sara"]},
                            {"key": "gone", "status": "removed", "users": ["old"]}]}),
                ITAsset(id=8, tenant_id=1, name="plain", asset_type="server")])
    db.commit()
    api = client(db)
    meta = api.get("/ai-systems/meta").json()
    assert [(h["id"], h["users"]) for h in meta["hosts"]] == [(7, ["ali.k", "sara", "svc_loan"])]
    r = api.post("/ai-systems/systems", json={**SYSTEM, "host_ids": [7, 8]})
    assert r.status_code == 201, r.text
    # only the tools this system uses (ollama) and their users; a machine without AI shows by name
    assert r.json()["hosts"] == [
        {"id": 7, "name": "SRV-LOAN-01", "ip": "10.0.0.7", "tools": [{"key": "ollama", "name": "Ollama"}], "users": ["ali.k", "svc_loan"]},
        {"id": 8, "name": "plain", "ip": None, "tools": [], "users": []}]
    assert "no longer in the inventory" in api.post("/ai-systems/systems", json={**SYSTEM, "name": "X", "host_ids": [99]}).json()["detail"]


def test_system_usage_counts_only_its_routes(db):
    from datetime import datetime
    from grc.ai_gateway.customer.models import AiGatewayRequest, AiGatewayRoute
    from grc.modules.ai_models.models import AiModelConnection
    db.add(AiModelConnection(id=2, tenant_id=1, name="Our OpenAI", provider="openai", base_url="https://x", source="manual", models=[]))
    db.add_all([AiGatewayRoute(id=1, tenant_id=1, name="loan-bot", connection_id=2, model="gpt-4o"),
                AiGatewayRoute(id=2, tenant_id=1, name="other", connection_id=2, model="gpt-4o")])
    now = datetime.utcnow()
    call = dict(tenant_id=1, created_at=now, endpoint="chat", status_code=200, key_name="web-app", tokens_in=10, tokens_out=5)
    db.add_all([AiGatewayRequest(request_id="a", route_name="loan-bot", outcome="ok", cost_usd=0.5, guardrail_decision="redacted", **call),
                AiGatewayRequest(request_id="b", route_name="loan-bot", outcome="blocked", guardrail_decision="blocked", **call),
                AiGatewayRequest(request_id="c", route_name="other", outcome="ok", **call)])
    db.commit()
    api = client(db)
    sid = api.post("/ai-systems/systems", json={**SYSTEM, "gateway_route_ids": [1]}).json()["id"]
    u = api.get(f"/ai-systems/systems/{sid}/usage").json()
    t = u["total"]
    assert (t["requests"], t["blocked"], t["masked"], t["cost_usd"]) == (2, 1, 1, 0.5)
    assert [(r["name"], r["requests"]) for r in u["routes"]] == [("loan-bot", 2)]
    assert u["keys"] == [{"name": "web-app", "requests": 2, "cost_usd": 0.5}]
    none = api.post("/ai-systems/systems", json={**SYSTEM, "name": "No routes"}).json()["id"]
    assert api.get(f"/ai-systems/systems/{none}/usage").json()["total"] is None
    assert client(db, NOBODY).get(f"/ai-systems/systems/{sid}/usage").status_code == 403


def test_permissions_view_and_manage(db):
    assert client(db, NOBODY).get("/ai-systems/systems").status_code == 403
    viewer = client(db, VIEWER)
    got = viewer.get("/ai-systems/systems")
    assert got.status_code == 200 and got.json()["can_manage"] is False
    assert viewer.post("/ai-systems/systems", json=SYSTEM).status_code == 403
    assert viewer.post("/ai-systems/risks", json=RISK).status_code == 403
    assert client(db).get("/ai-systems/meta").json()["can_manage"] is True


def test_help_desk_use_cases_are_listed_and_linked(db):
    item, q = usecase_form(db)
    other = HDRequestItem(tenant_id=1, code="REQ-LAPTOP", name="Laptop")
    db.add(other)
    db.commit()
    t = ticket(db, item.id, {q["Purpose"]: "Answer card questions", q["Owner"]: "v@bank.local",
                             q["Data classes it will handle"]: ["Customer data"], q["Who is affected"]: "Customers",
                             q["AI tools"]: ["chatgpt"], q["Are there known risks?"]: True,
                             q["Risks and how they are controlled"]: "May give wrong fees; answers reviewed"})
    ticket(db, other.id, {}, subject="New laptop")
    ticket(db, item.id, {}, subject="Draft", approval="pending_approval")
    api = client(db)
    got = api.get("/ai-systems/use-cases").json()
    assert got["form"]["item_id"] == item.id and got["form"]["category_id"] == item.category_id
    ucs = {u["subject"]: u for u in got["use_cases"]}
    assert set(ucs) == {"Chatbot for card queries", "Draft"}         # the laptop request is not a use case
    u = ucs["Chatbot for card queries"]
    assert (u["purpose"], u["owner"], u["affected"], u["decision"]) == ("Answer card questions", "Vikram Viewer", "Customers", "approved")
    assert u["data_classes"] == ["Customer data"] and u["ai_tools"][0]["key"] == "chatgpt" and u["known_risks"] is True
    assert ucs["Draft"]["decision"] == "waiting" and ucs["Draft"]["purpose"] is None
    sid = api.post("/ai-systems/systems", json=SYSTEM).json()["id"]
    linked = api.put(f"/ai-systems/use-cases/{t.id}/system", json={"system_id": sid})
    assert linked.status_code == 200 and linked.json()["system"] == {"id": sid, "name": SYSTEM["name"]}
    assert api.get("/ai-systems/systems").json()["systems"][0]["use_cases"] == 1
    assert api.put("/ai-systems/use-cases/999/system", json={"system_id": sid}).status_code == 404
    assert api.put(f"/ai-systems/use-cases/{t.id}/system", json={"system_id": None}).json()["system"] is None


def test_risks_score_overdue_links_and_delete(db):
    item, q = usecase_form(db)
    t = ticket(db, item.id, {q["Purpose"]: "x"})
    api = client(db)
    sid = api.post("/ai-systems/systems", json=SYSTEM).json()["id"]
    past = (date.today() - timedelta(days=3)).isoformat()
    r = api.post("/ai-systems/risks", json={**RISK, "system_id": sid, "use_case_ticket_id": t.id, "review_date": past})
    assert r.status_code == 201, r.text
    v = r.json()
    assert (v["score"], v["level"], v["overdue"], v["owner"], v["source"]) == (16, "critical", True, "Ayesha Admin", "Entered here")
    assert v["system"]["name"] == SYSTEM["name"] and v["use_case"]["subject"] == "Chatbot for card queries"
    stored = db.get(Risk, v["id"])
    assert stored.register_type == "AI" and stored.inherent_score == 16 and stored.treatment_plan == "Quarterly fairness test"
    assert api.post("/ai-systems/risks", json={**RISK, "likelihood": 6}).status_code == 422
    assert api.post("/ai-systems/risks", json={**RISK, "use_case_ticket_id": 999}).status_code == 422
    closed = api.put(f"/ai-systems/risks/{v['id']}", json={**RISK, "status": "closed", "likelihood": 2, "impact": 2,
                                                          "system_id": sid, "review_date": past}).json()
    assert (closed["score"], closed["level"], closed["overdue"]) == (4, "low", False)   # a closed risk is never past review
    assert api.get("/ai-systems/systems").json()["systems"][0]["risks"]["open"] == 0
    # deleting the system keeps the risk, without the link
    assert api.delete(f"/ai-systems/systems/{sid}").status_code == 204
    assert api.get("/ai-systems/risks").json()["risks"][0]["system"] is None
    assert api.delete(f"/ai-systems/risks/{v['id']}").status_code == 204 and db.get(Risk, v["id"]) is None


def test_template_risks_are_in_the_register_but_not_deletable(db):
    risk = Risk(tenant_id=1, title="AI Risk: HR screening bot", category="technology", source_type="ai_risk_import",
                inherent_likelihood=3, inherent_impact=3, inherent_score=9, status="open")
    db.add(risk)
    db.commit()
    api = client(db)
    got = api.get("/ai-systems/risks").json()["risks"]
    assert [(r["title"], r["source"], r["level"], r["can_delete"]) for r in got] == [("AI Risk: HR screening bot", "AI risk template", "medium", False)]
    assert api.delete(f"/ai-systems/risks/{risk.id}").status_code == 409
    db.add(Risk(tenant_id=1, title="A credit risk, not AI", category="financial", status="open"))
    db.commit()
    assert len(api.get("/ai-systems/risks").json()["risks"]) == 1


def test_suggested_risks_from_open_ai_findings(db):
    def finding(vid, title, sev, host, status="open", family="AI Discovery"):
        db.add(Vulnerability(tenant_id=1, vuln_id=vid, title=title, severity=sev, affected_host=host, status=status,
                             plugin_family=family, recommendation="Bind it to 127.0.0.1"))
    for i in range(7):
        finding(f"A{i}", "Unapproved AI tool: ChatGPT", "low", f"pc{i}")
    finding("B1", "AI runtime exposed on the network: Ollama", "high", "srv1")
    finding("B2", "AI runtime exposed on the network: Ollama", "high", "srv1")      # same host twice: one host
    finding("C1", "Rejected AI tool: DeepSeek", "medium", "pc1", status="resolved")   # closed: no suggestion
    finding("D1", "OpenSSH 7.2 vulnerable", "critical", "srv1", family="General")     # not an AI finding
    db.commit()
    api = client(db)
    sug = api.get("/ai-systems/risks/suggested").json()["suggestions"]
    assert [(s["title"], s["likelihood"], s["impact"], s["host_count"], s["findings"]) for s in sug] == [
        ("Unapproved AI tool: ChatGPT", 4, 2, 7, 7), ("AI runtime exposed on the network: Ollama", 2, 4, 1, 2)]
    # accepting one registers it from the finding; it is not suggested again
    s = sug[1]
    made = api.post("/ai-systems/risks", json={**RISK, "title": s["title"], "likelihood": s["likelihood"],
                                               "impact": s["impact"], "finding_key": s["finding_key"]}).json()
    assert made["source"] == "AI finding" and made["finding_key"] == s["finding_key"]
    assert [x["title"] for x in api.get("/ai-systems/risks/suggested").json()["suggestions"]] == ["Unapproved AI tool: ChatGPT"]


def test_summary_functions_for_compliance_checks(db):
    item, q = usecase_form(db)
    t = ticket(db, item.id, {q["Purpose"]: "x"})
    api = client(db)
    a = api.post("/ai-systems/systems", json=SYSTEM).json()["id"]
    api.post("/ai-systems/systems", json={**SYSTEM, "name": "Fraud model", "owner_user_id": None})
    api.post("/ai-systems/systems", json={**SYSTEM, "name": "Old bot", "owner_user_id": None, "stage": "retired"})
    api.put(f"/ai-systems/use-cases/{t.id}/system", json={"system_id": a})
    past, soon = date.today() - timedelta(days=1), date.today() + timedelta(days=30)
    api.post("/ai-systems/risks", json={**RISK, "review_date": past.isoformat()})
    api.post("/ai-systems/risks", json={**RISK, "title": "Leak", "likelihood": 1, "impact": 2, "owner_user_id": None,
                                        "review_date": soon.isoformat()})
    assert summary.systems_with_owner(db, 1) == {"total": 2, "with_owner": 1}      # the retired one does not count
    late = summary.open_risks_past_review(db, 1)
    assert [(x["title"], x["review_date"]) for x in late] == [(RISK["title"], past.isoformat())]
    s = summary.summary(db, 1)
    assert s["systems"]["by_stage"] == {"live": 2, "retired": 1} and s["use_cases"] == {"total": 1, "approved": 1, "linked_to_system": 1}
    assert s["risks"] == {"open": 2, "high_or_critical": 1, "past_review": 1, "without_owner": 1, "suggested": 0}
    assert api.get("/ai-systems/summary").json()["past_review"][0]["title"] == RISK["title"]


def test_export_workbook_has_three_sheets_and_no_formulas(db):
    api = client(db)
    api.post("/ai-systems/systems", json={**SYSTEM, "purpose": "=HYPERLINK(\"http://evil\")"})
    api.post("/ai-systems/risks", json=RISK)
    r = api.get("/ai-systems/export")
    assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Systems", "Use cases", "Risks"]
    row = [c.value for c in wb["Systems"][2]]
    assert row[0] == "Credit scoring model" and row[4].startswith("'=")         # typed formula stays text
    assert wb["Risks"]["E2"].value == 16


def test_full_schema_on_postgres():
    """The tables build in the real schema and the register's queries (NULLS LAST, JSON links) run on Postgres."""
    from tests.pg_scratch import scratch_session
    with scratch_session(full_schema=True) as pg:
        pg.add(Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email=ADMIN, settings={}))
        pg.add(GRCUser(id=1, username="admin", email=ADMIN))
        pg.commit()
        api = client(pg)
        sid = api.post("/ai-systems/systems", json=SYSTEM).json()["id"]
        assert api.post("/ai-systems/risks", json={**RISK, "system_id": sid}).status_code == 201
        assert api.post("/ai-systems/risks", json={**RISK, "title": "b", "likelihood": 1}).status_code == 201
        assert [r["score"] for r in api.get("/ai-systems/risks").json()["risks"]] == [16, 4]
        assert api.get("/ai-systems/systems").json()["systems"][0]["risks"] == {"open": 1, "top_score": 16}
        assert api.get("/ai-systems/summary").status_code == 200
        assert api.get("/ai-systems/export").status_code == 200
