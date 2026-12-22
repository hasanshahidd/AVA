"""API categories: domain / channel / exposure / sensitivity rules, the why and confidence, manual override
kept across syncs (and audited), the risk inputs written to the asset, and the bank API map."""
import ipaddress
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AssetRelationship, AuditLog, Base, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.api_security import classify as C, router_sources as RS, service as S
from grc.modules.api_security.models import ApiSpec
from grc.modules.api_security.sources import traffic
from grc.modules.api_security.sources.upsert import add_many, upsert_found_api

TID = 1
PUBLIC_IP = "203.0.113.10"


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", (PUBLIC_IP, 0))])
    monkeypatch.setattr(S, "_own_addresses", lambda: {ipaddress.ip_address("198.51.100.7")})


@pytest.fixture()
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng, tables=[ITAsset.__table__, ApiSpec.__table__, AssetRelationship.__table__,
                                          Vulnerability.__table__, VulnerabilityAssetLink.__table__,
                                          AuditLog.__table__])
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    yield s
    s.close()


def ops(*pairs):
    return [{"method": m, "path": p, "tags": [], "operation_id": "", "summary": "", "fields": f}
            for m, p, *rest in pairs for f in [rest[0] if rest else []]]


TRANSFER_SPEC = {
    "openapi": "3.0.3", "info": {"title": "Funds Transfer", "version": "1"},
    "servers": [{"url": "https://api.bank.test/v2"}],
    "components": {"schemas": {"Transfer": {"type": "object", "properties": {
        "fromAccountNumber": {"type": "string"}, "amount": {"type": "number"}, "otp": {"type": "string"}}}}},
    "paths": {
        "/transfers": {"post": {"tags": ["Transfers"], "operationId": "createTransfer",
                                "requestBody": {"content": {"application/json": {
                                    "schema": {"$ref": "#/components/schemas/Transfer"}}}}}},
        "/transfers/{id}": {"get": {"operationId": "getTransfer"}},
        "/payees": {"get": {"summary": "List beneficiaries"}},
    },
}


# ── rules ──────────────────────────────────────────────────────────────────────────────────────

def test_payments_spec_domain_sensitivity_and_why():
    r = C.classify_api("Funds Transfer", {"base_url": "https://api.bank.test/v2"}, C.spec_operations(TRANSFER_SPEC))
    assert r["domain"] == "payments"
    assert {"financial", "credentials"} <= set(r["sensitivity"])     # fromAccountNumber/amount, otp ($ref resolved)
    assert r["confidence"] > 0.5
    assert any("transfer" in w for w in r["why"]) and any("sensitivity" in w for w in r["why"])


@pytest.mark.parametrize("name,base,op_list,domain,channels,exposure,sens", [
    ("Customer API", "https://api.bank.test/customer",
     ops(("GET", "/customers/{cnic}", ["cnic", "fullName", "phoneNumber"]), ("GET", "/customers/{id}/kyc")),
     "customer", [], "unknown", ["pii"]),
    ("Card API", "https://cards.bank.test", ops(("POST", "/cards/{id}/block"), ("PUT", "/cards/{id}/limits")),
     "cards", [], "unknown", ["none"]),
    ("Loans", "https://api.bank.test/loans", ops(("GET", "/loans/{id}/installments")), "loans", [], "unknown", ["none"]),
    ("HR", "https://hr.bank.local/api", ops(("GET", "/employees"), ("POST", "/leave")),
     "internal", ["internal"], "internal", ["none"]),
    ("Mobile banking API", "https://mapi.bank.test/v1", ops(("GET", "/accounts/{id}/balance")),
     "accounts", ["mobile"], "internet", ["financial"]),
    ("Open banking", "https://openbanking.bank.test/v1", ops(("GET", "/consents"), ("GET", "/accounts")),
     "partner", ["partner"], "partner", ["none"]),
    ("Verisys", "https://api.nadra.gov.pk/verisys", ops(("POST", "/verify")), "customer", ["outbound"], "unknown",
     ["none"]),
    ("Thing", "https://x.bank.test", ops(("GET", "/foo")), "other", [], "unknown", ["none"]),
    ("Notify", "http://10.1.2.3:8080", ops(("POST", "/sms/send"), ("POST", "/otp")), "notifications", ["internal"],
     "internal", ["credentials"]),
])
def test_rule_table(name, base, op_list, domain, channels, exposure, sens):
    r = C.classify_api(name, {"base_url": base}, op_list)
    assert (r["domain"], r["channels"], r["exposure"], r["sensitivity"]) == (domain, channels, exposure, sens), r["why"]
    if domain == "other":
        assert r["confidence"] == 0


def test_source_channel_and_internet_flag():
    props = {"base_url": "https://x.bank.test", "sources": {"mobile_app": {"label": "Mobile app file",
                                                                             "channel": "mobile"}}}
    r = C.classify_api("x", props, [])
    assert r["channels"] == ["mobile"] and r["exposure"] == "internet"
    assert any("found by Mobile app file" in w for w in r["why"])
    assert C.classify_api("y", {"base_url": "https://y.bank.local"}, [], internet_facing=True)["exposure"] == "internet"


def test_operations_are_classified_one_by_one():
    out = [C.classify_operation(o) for o in C.spec_operations(TRANSFER_SPEC)]
    assert {o["path"]: o["domain"] for o in out} == {"/transfers": "payments", "/transfers/{id}": "payments",
                                                    "/payees": "payments"}


def test_bank_can_add_its_own_domain(tmp_path, monkeypatch):
    extra = tmp_path / "bank.yaml"
    extra.write_text("domains:\n  zakat:\n    label: Zakat\n    keywords: [zakat, ushr]\n", encoding="utf-8")
    monkeypatch.setenv("API_CATEGORIES_EXTRA", str(extra))
    C.categories.cache_clear()
    try:
        assert C.classify_api("z", {"base_url": "https://z.bank.test"}, ops(("GET", "/zakat/deductions")))["domain"] == "zakat"
        assert "accounts" in {d["key"] for d in C.public_lists()["domains"]}      # the shipped list is kept
    finally:
        monkeypatch.delenv("API_CATEGORIES_EXTRA")
        C.categories.cache_clear()


# ── stored on the asset ────────────────────────────────────────────────────────────────────────

def _spec_api(db, internet=True):
    return S.create_api(db, TID, text=json.dumps(TRANSFER_SPEC), internet_facing=internet)


def test_risk_inputs_written_and_criticality_raised(db):
    a = _spec_api(db)
    C.apply(db, a)
    db.commit()
    assert a.business_function == "Payments / transfers" and a.data_classification == "restricted"
    assert a.criticality == "critical" and a.criticality_score >= 8.5      # payments + internet + restricted
    internal = S.create_api(db, TID, text=json.dumps({**TRANSFER_SPEC, "servers": [{"url": "https://api2.bank.test"}]}),
                            internet_facing=False)
    C.apply(db, internal)
    assert internal.criticality_score < a.criticality_score


def test_a_field_a_person_set_is_never_overwritten(db):
    a = _spec_api(db)
    a.business_function, a.data_classification = "Treasury desk", "internal"
    db.commit()
    C.apply(db, a)
    assert (a.business_function, a.data_classification) == ("Treasury desk", "internal")


def test_manual_override_kept_across_syncs_and_audited(db, monkeypatch):
    from starlette.requests import Request
    monkeypatch.setattr(RS, "_tid", lambda db, user: TID)
    a = _spec_api(db, internet=False)

    class U:
        id, email = 7, "analyst@bank.test"
    req = Request({"type": "http", "method": "PUT", "path": "/", "headers": [], "client": ("10.0.0.5", 1)})
    out = RS.put_classification(a.id, RS.ClassificationIn(domain="loans", channels=["branch"], exposure="internal"),
                                req, db=db, user=U())
    assert out["domain"] == "loans" and out["channels"] == ["branch"] and out["manual_by"] == "analyst@bank.test"
    audit = db.query(AuditLog).filter(AuditLog.action == "api_security.classification_changed").one()
    assert audit.resource_id == a.id
    # next syncs: a map refresh, a traffic file adding a mobile channel source
    C.ensure_all(db, TID)
    add_many(db, TID, {"https://api.bank.test": [{"path": "/v2/accounts", "methods": ["GET"]}]},
             source="mobile_app", label="Mobile app file", channel="mobile")
    db.refresh(a)
    eff = C.effective(a.platform_properties)
    assert (eff["domain"], eff["channels"], eff["exposure"]) == ("loans", ["branch"], "internal")
    assert a.platform_properties["classification"]["auto"]["domain"] == "payments"   # auto still computed
    assert "mobile" in a.platform_properties["classification"]["auto"]["channels"]
    # clearing a field puts it back to automatic
    C.set_manual(db, a, {"domain": None})
    assert C.effective(a.platform_properties)["domain"] == "payments"


def test_unknown_manual_value_refused(db):
    a = _spec_api(db)
    with pytest.raises(ValueError):
        C.set_manual(db, a, {"domain": "casino"})
    with pytest.raises(ValueError):
        C.set_manual(db, a, {"exposure": ["internet"]})


def test_bank_map_counts(db):
    a = _spec_api(db)
    v = Vulnerability(tenant_id=TID, vuln_id="V-1", title="BOLA", severity="high", status="open")
    db.add(v)
    db.flush()
    db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=a.id))
    upsert_found_api(db, TID, base_url="https://hr.bank.test/api", source="manual", label="Manual entry",
                     routes=[{"path": "/employees", "methods": ["GET"]}])
    db.commit()
    m = C.bank_map(db, TID)
    dom = {d["key"]: d for d in m["domains"]}
    assert dom["payments"]["count"] == 1 and dom["payments"]["open_findings"] == 1 and dom["payments"]["api_ids"] == [a.id]
    assert dom["internal"]["count"] == 1
    assert {x["key"] for x in m["channels"]} >= {"mobile", "web", "partner", "branch", "atm_pos", "internal", "outbound"}
    hr = next(x for x in m["apis"] if x["name"] == "hr.bank.test")
    assert hr["found_by"] == ["Manual entry"]


def test_traffic_routes_feed_classification(db):
    r = traffic.parse(b"10.0.0.1 - - [10/Oct/2026:13:55:36 +0500] \"GET /cards/4111111111111111/limits HTTP/1.1\" 200 1\n",
                      "https://cardsvc.bank.test")
    out = add_many(db, TID, r["routes"], source="access_log", label="Access log", channel=None)
    a = db.get(ITAsset, out["added"][0]["id"])
    eff = C.effective(a.platform_properties)
    assert eff["domain"] == "cards" and a.regulated_data_type in ("none", None, "pci")


def test_findings_priority_raised_by_classification(db):
    a = S.create_api(db, TID, text=json.dumps(TRANSFER_SPEC), internet_facing=False)
    a.platform_properties = {**a.platform_properties, "classification": {"manual": {"domain": "other", "exposure": "unknown",
                                                                                   "sensitivity": ["none"]}}}
    v = Vulnerability(tenant_id=TID, vuln_id="V-2", title="Broken auth", severity="high", status="open", cvss_score=7.5)
    db.add(v)
    db.flush()
    db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=a.id))
    db.commit()
    from grc.modules.vuln_management.enrichment.enrichment_service import recompute_composite_priority
    C.apply(db, a)
    low = recompute_composite_priority(v, db)          # baseline: the API not yet seen as sensitive / internet
    assert low is not None
    C.set_manual(db, a, {"domain": None, "exposure": "internet", "sensitivity": None})   # payments, internet, financial
    db.commit()
    assert a.criticality == "critical" and v.composite_priority > low     # recomputed by the classification


def test_report_builder_groups_apis_by_domain(db, monkeypatch):
    """The domain lands in business_function, which the Report Builder's assets dataset already groups by."""
    import importlib
    from types import SimpleNamespace
    rr = importlib.import_module("grc.routers.reporting_router")
    monkeypatch.setattr(rr, "_user_can", lambda *a, **k: True)
    monkeypatch.setattr(rr, "get_user_tenants", lambda *a, **k: [TID])
    rr.Tenant.__table__.create(db.get_bind(), checkfirst=True)
    C.apply(db, _spec_api(db))
    upsert_found_api(db, TID, base_url="https://cards.bank.test", source="manual", label="Manual entry",
                     routes=[{"path": "/cards/{id}/block", "methods": ["POST"]}])
    db.add(ITAsset(tenant_id=TID, name="db01", asset_type="server", business_function="Payments / transfers"))
    db.commit()
    agg = rr.aggregate_dataset(rr.AggregateBody(dataset="assets", group_by=["business_function"], asset_categories=["api"],
                                                measures=[rr.AggregateMeasureSpec(id="n", fn="count")]),
                               db=db, user=SimpleNamespace(id=1, email="t@x"))
    assert {r["business_function"]: r["m_n"] for r in agg["rows"]} == {"Payments / transfers": 1,
                                                                    "Cards (cardholder data, PCI)": 1}


def test_map_skips_unchanged_apis(db, monkeypatch):
    a = _spec_api(db)
    C.ensure_all(db, TID)
    calls = []
    real = C.apply
    monkeypatch.setattr(C, "apply", lambda d, x: calls.append(x.id) or real(d, x))
    C.ensure_all(db, TID)
    assert calls == []                                    # nothing changed: the spec is not re-read
    upsert_found_api(db, TID, base_url="https://api.bank.test/v2", source="har", label="HAR file", channel="web",
                     routes=[{"path": "/statements", "methods": ["GET"]}])
    calls.clear()
    C.ensure_all(db, TID)
    assert calls == [a.id]
