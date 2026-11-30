"""Power BI / OData feed: the $filter parser (valid forms, typed literals, injection and
fuzz inputs), $select / $orderby / $count, server-driven paging with @odata.nextLink,
the read-only scope (a feed key can't write, a write key can't read), Basic auth, tenant
scoping and the $metadata document. SQLite + StaticPool, the feed's DB dependency
overridden, no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-odata")

import base64
import json
import xml.etree.ElementTree as ET
from urllib.parse import urljoin
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, HDTicketWorklog, ITAsset, Team, get_db
from grc.models._60_helpdesk_native_models import (
    HDDepartment, HDServiceLevelAgreement, HDTicket, HDTicketFeedbackOption, HDTicketPriority,
    HDTicketStatus, HDTicketType,
)
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem
from grc.modules.itsm_integrations import odata as O
from grc.modules.itsm_integrations import router as R
from grc.modules.itsm_integrations import service as S
from grc.modules.itsm_integrations.models import ItsmAlertLink, ItsmApiKey

ROOT = "/itsm-integrations/odata/acme"


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        ItsmApiKey.__table__, ItsmAlertLink.__table__, ITAsset.__table__, HDConfigurationItem.__table__,
        HDTicketStatus.__table__, HDTicketPriority.__table__, HDTicketType.__table__, HDDepartment.__table__,
        Team.__table__, HDServiceLevelAgreement.__table__, HDTicketFeedbackOption.__table__,
        HDTicket.__table__, HDTicketWorklog.__table__,
    ])
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicketStatus(id=1, tenant_id=1, label_agent="Open", category="Open"),
               HDTicketPriority(id=1, tenant_id=1, name="High", level="High"),
               HDServiceLevelAgreement(id=1, tenant_id=1, service_level="Gold", enabled=True)])
    for i in range(1, 6):
        s.add(HDTicket(id=i, tenant_id=1, subject=f"T{i}", status_id=1, priority_id=1, status_category="Open",
                       sla_id=1, response_by=datetime(2026, 11, 1, 10), feedback_rating=0.8 if i == 2 else None,
                       first_responded_on=datetime(2026, 11, 1, 9 if i % 2 else 11),
                       created_at=datetime(2026, 11, i, 8)))
    s.add(HDTicket(id=99, tenant_id=2, subject="Other tenant", created_at=datetime(2026, 11, 1)))
    s.add(HDTicketWorklog(tenant_id=1, ticket_id=1, agent="a@x", minutes=30, work_date=datetime(2026, 11, 1).date(),
                          billable=True))
    s.commit()
    yield s
    s.close()


@pytest.fixture()
def client(db):
    R._hits.clear()
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[O.feed_db] = lambda: db
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def feed_key(db, tid=1):
    return S.create_key(db, tid, "Power BI", ["reporting:read"], "admin@x")[1]


def get(client, path, key, **params):
    return client.get(f"{ROOT}{path}", params=params, headers={"X-API-Key": key})


def es(name="Tickets"):
    return O.SETS[name]


# ── $filter parser ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, expected", [
    ("Id eq 3", [("Id", "eq", 3)]),
    ("Subject eq 'O''Brien'", [("Subject", "eq", "O'Brien")]),
    ("Id ge 2 and Id le 4", [("Id", "ge", 2), ("Id", "le", 4)]),
    ("(Id gt 1) and (Status eq 'Open' and IsMajor eq false)",
     [("Id", "gt", 1), ("Status", "eq", "Open"), ("IsMajor", "eq", False)]),
    ("CreatedAt ge 2026-11-02T00:00:00Z", [("CreatedAt", "ge", datetime(2026, 11, 2))]),
    ("CreatedAt lt 2026-11-02T05:00:00+05:00", [("CreatedAt", "lt", datetime(2026, 11, 2))]),
    ("CreatedAt ge 2026-11-02", [("CreatedAt", "ge", datetime(2026, 11, 2))]),
    ("FeedbackRating ge 0.5", [("FeedbackRating", "ge", 0.5)]),
    ("Team eq null", [("Team", "eq", None)]),
    ("  ", []),
])
def test_filter_parses(text, expected):
    got = [(p.name, op, v) for p, op, v in O.parse_filter(es(), text)]
    assert got == expected


@pytest.mark.parametrize("text", [
    "Id eq 1; DROP TABLE grc_hd_ticket",
    "Id eq 1 or 1 eq 1",
    "not Id eq 1",
    "Id eq 1)--",
    "Id eq 1 --",
    "Id eq 1 /* x */",
    "Subject eq \"x\"",
    "Subject eq 'unterminated",
    "Subject like '%a%'",
    "__class__ eq 1",
    "subject eq 'x'",                     # property names are case-sensitive
    "Subject eq __import__('os')",
    "Subject eq Subject",                 # property-to-property comparisons are not allowed
    "startswith(Subject,'a')",
    "Id eq 'one'", "Id eq 1.5", "Id eq 99999999999", "Subject eq 5", "IsMajor eq 1",
    "IsMajor gt false", "Team gt null",
    "CreatedAt ge 2026-13-45", "CreatedAt ge 2026-02-30T00:00:00Z",
    "Id eq", "Id", "and", "Id eq 1 and", "(Id eq 1", "Id eq 1)", "()",
    "(" * 20 + "Id eq 1" + ")" * 20,
    " and ".join(["Id eq 1"] * 30),
    "Subject eq '" + "a" * 600 + "'",
    "Id eq 1" + " " * 2100,
    "Id eq 1\x00", "Id ëq 1", "Id eq ０",
])
def test_filter_rejects_bad_or_hostile_input(text):
    with pytest.raises(O.ODataError):
        O.parse_filter(es(), text)


def test_injection_text_is_only_ever_a_bound_value(client, db):
    key = feed_key(db)
    r = get(client, "/Tickets", key, **{"$filter": "Subject eq 'x'' OR ''1''=''1' and Id ge 0"})
    assert r.status_code == 200 and r.json()["value"] == []
    r = get(client, "/Tickets", key, **{"$filter": "Subject eq 'T1''; DROP TABLE grc_hd_ticket; --'"})
    assert r.status_code == 200 and r.json()["value"] == []
    assert db.query(HDTicket).count() == 6          # nothing was executed


def test_bad_query_options_are_400_with_odata_error(client, db):
    key = feed_key(db)
    for params in ({"$filter": "Id eq 1 or Id eq 2"}, {"$select": "Id,Password"}, {"$orderby": "Id; drop"},
                   {"$top": "-1"}, {"$skip": "abc"}, {"$expand": "Team"}, {"$count": "yes"}, {"$format": "xml"}):
        r = get(client, "/Tickets", key, **params)
        assert r.status_code == 400, params
        assert r.json()["error"]["code"] == "BadRequest"


# ── query results ───────────────────────────────────────────────────────────

def test_select_filter_orderby_count(client, db):
    key = feed_key(db)
    r = get(client, "/Tickets", key, **{"$select": "Id,Subject,Status", "$filter": "Id ge 2 and Id le 4",
                                         "$orderby": "Id desc", "$count": "true"})
    body = r.json()
    assert r.headers["OData-Version"] == "4.0"
    assert body["@odata.count"] == 3
    assert body["value"] == [{"Id": 4, "Subject": "T4", "Status": "Open"}, {"Id": 3, "Subject": "T3", "Status": "Open"},
                             {"Id": 2, "Subject": "T2", "Status": "Open"}]
    assert body["@odata.context"].endswith("$metadata#Tickets(Id,Subject,Status)")
    full = get(client, "/Tickets", key, **{"$filter": "Id eq 1"}).json()["value"][0]
    assert (full["Priority"], full["CreatedAt"], full["Team"]) == ("High", "2026-11-01T08:00:00Z", None)


def test_sla_outcomes_csat_and_worklogs(client, db):
    key = feed_key(db)
    sla = get(client, "/SlaOutcomes", key, **{"$filter": "ResponseMet eq false"}).json()["value"]
    assert [(s["TicketId"], s["Sla"], s["ResponseMet"]) for s in sla] == [(2, "Gold", False), (4, "Gold", False)]
    assert [c["TicketId"] for c in get(client, "/Csat", key).json()["value"]] == [2]
    wl = get(client, "/Worklogs", key).json()["value"]
    assert [(w["TicketId"], w["Minutes"], w["WorkDate"], w["Billable"]) for w in wl] == [(1, 30, "2026-11-01", True)]


def test_server_driven_paging_with_next_link(client, db, monkeypatch):
    monkeypatch.setattr(O, "PAGE_MAX", 2)
    key = feed_key(db)
    seen, url, pages = [], f"{ROOT}/Tickets?$select=Id", 0
    while url:
        body = client.get(url, headers={"X-API-Key": key}).json()
        seen += [v["Id"] for v in body["value"]]
        url = body.get("@odata.nextLink") and urljoin(url, body["@odata.nextLink"])  # relative link
        pages += 1
    assert (seen, pages) == ([1, 2, 3, 4, 5], 3)     # tenant 2's ticket never appears

    body = get(client, "/Tickets", key, **{"$top": "3", "$select": "Id"}).json()
    assert [v["Id"] for v in body["value"]] == [1, 2]
    nxt = urljoin(f"{ROOT}/Tickets", body["@odata.nextLink"])
    assert "$skip=2" in nxt and "$top=1" in nxt
    last = client.get(nxt, headers={"X-API-Key": key}).json()
    assert [v["Id"] for v in last["value"]] == [3] and "@odata.nextLink" not in last


def test_next_link_uses_the_configured_url_never_the_host_headers(client, db, monkeypatch):
    monkeypatch.setattr(O, "PAGE_MAX", 1)
    monkeypatch.delenv("HELPDESK_PORTAL_URL", raising=False)
    key = feed_key(db)
    url = f"{ROOT}/Tickets"
    spoof = {"X-API-Key": key, "X-Forwarded-Host": "evil.example", "Host": "evil.example"}
    body = client.get(url, headers=spoof).json()
    assert body["@odata.nextLink"].startswith("Tickets?") and "evil" not in json.dumps(body)
    monkeypatch.setenv("HELPDESK_PORTAL_URL", "https://desk.example.com/")
    body = client.get(url, headers=spoof).json()
    assert body["@odata.nextLink"].startswith("https://desk.example.com/api/itsm-integrations/odata/acme/Tickets?")
    assert body["@odata.context"].startswith("https://desk.example.com/api/itsm-integrations/odata/acme/$metadata")


def test_unknown_tenant_is_the_same_401_as_a_bad_key(monkeypatch):
    import asyncio
    from fastapi import HTTPException
    monkeypatch.setattr(O, "_active_slug", lambda slug: None)

    async def first():
        return await O.feed_db(None, "nobody").__anext__()
    with pytest.raises(HTTPException) as e:
        asyncio.run(first())
    assert e.value.status_code == 401 and e.value.detail == O._unauthorized().detail


def test_skip_is_capped(client, db):
    key = feed_key(db)
    assert get(client, "/Tickets", key, **{"$skip": str(O.SKIP_MAX)}).status_code == 200
    assert get(client, "/Tickets", key, **{"$skip": str(O.SKIP_MAX + 1)}).status_code == 400


def test_free_text_needs_a_key_created_with_it(client, db):
    db.query(HDTicket).filter(HDTicket.id == 2).update({"feedback_extra": "call me on 0300-1234567"})
    db.query(HDTicketWorklog).update({"note": "reset the CFO's password"})
    db.commit()
    plain = feed_key(db)
    assert "Comment" not in get(client, "/Csat", plain).json()["value"][0]
    assert "Note" not in get(client, "/Worklogs", plain).json()["value"][0]
    for opts in ({"$select": "Note"}, {"$filter": "Note eq 'x'"}, {"$orderby": "Note"}):
        assert get(client, "/Worklogs", plain, **opts).status_code == 400   # can't probe it either
    assert 'Name="Comment"' not in get(client, "/$metadata", plain).text
    full = S.create_key(db, 1, "BI text", ["reporting:read", "reporting:free_text"], "admin@x")[1]
    assert get(client, "/Csat", full).json()["value"][0]["Comment"] == "call me on 0300-1234567"
    assert get(client, "/Worklogs", full).json()["value"][0]["Note"] == "reset the CFO's password"
    with pytest.raises(ValueError):
        S.create_key(db, 1, "bad", ["reporting:free_text"], "admin@x")
    with pytest.raises(ValueError):
        S.create_key(db, 1, "bad", ["reporting:free_text", "reporting:read", "tickets:create"], "admin@x")


# ── auth + scope ────────────────────────────────────────────────────────────

def test_no_or_wrong_key_is_401_with_basic_challenge(client, db):
    r = client.get(f"{ROOT}/Tickets")
    assert r.status_code == 401 and r.headers["WWW-Authenticate"].startswith("Basic")
    write_key = S.create_key(db, 1, "SIEM", ["tickets:create", "alerts:ingest"], "admin@x")[1]
    assert get(client, "/Tickets", write_key).status_code == 401     # a write key can't read the feed
    assert get(client, "", write_key).status_code == 401


def test_basic_auth_password_is_the_key(client, db):
    key = feed_key(db)
    tok = base64.b64encode(f"powerbi:{key}".encode()).decode()
    assert client.get(f"{ROOT}/Tickets", headers={"Authorization": f"Basic {tok}"}).status_code == 200
    bad = base64.b64encode(b"powerbi:itsm_nope").decode()
    assert client.get(f"{ROOT}/Tickets", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    assert client.get(f"{ROOT}/Tickets", headers={"Authorization": "Basic !!!"}).status_code == 401


def test_feed_key_cannot_write_and_cannot_be_combined(client, db):
    key = feed_key(db)
    r = client.post("/itsm-integrations/intake/tickets", json={"subject": "x"}, headers={"X-API-Key": key})
    assert r.status_code == 401
    r = client.post("/itsm-integrations/intake/alerts", json={"title": "x"}, headers={"X-API-Key": key})
    assert r.status_code == 401
    with pytest.raises(ValueError, match="read-only"):
        S.create_key(db, 1, "Mixed", ["reporting:read", "tickets:create"], "admin@x")
    assert client.post(f"{ROOT}/Tickets", headers={"X-API-Key": key}).status_code == 405


def test_revoked_key_and_other_tenant_key(client, db):
    row, raw = S.create_key(db, 1, "Power BI", ["reporting:read"], "admin@x")
    S.revoke_key(db, 1, row.id)
    assert get(client, "/Tickets", raw).status_code == 401
    other = feed_key(db, tid=2)
    assert [v["Id"] for v in get(client, "/Tickets", other).json()["value"]] == [99]


# ── documents ───────────────────────────────────────────────────────────────

def test_service_document_and_metadata(client, db):
    key = feed_key(db)
    svc = get(client, "", key).json()
    assert [v["name"] for v in svc["value"]] == ["Tickets", "Worklogs", "SlaOutcomes", "Csat"]
    assert svc["value"][0]["url"] == "Tickets"  # relative to the service root (no HELPDESK_PORTAL_URL here)
    r = get(client, "/$metadata", key)
    assert r.headers["content-type"].startswith("application/xml")
    ns = {"e": "http://docs.oasis-open.org/odata/ns/edm"}
    root = ET.fromstring(r.content)
    assert [s.get("Name") for s in root.iter(f"{{{ns['e']}}}EntitySet")] == list(O.SETS)
    ticket = next(t for t in root.iter(f"{{{ns['e']}}}EntityType") if t.get("Name") == "Ticket")
    assert {p.get("Name"): p.get("Type") for p in ticket.iter(f"{{{ns['e']}}}Property")}["CreatedAt"] == "Edm.DateTimeOffset"
    assert get(client, "/Nope", key).status_code == 404


def test_rate_limit_per_key(client, db, monkeypatch):
    monkeypatch.setattr(R, "RATE_PER_MIN", 2)
    key = feed_key(db)
    assert [get(client, "/Csat", key).status_code for _ in range(3)] == [200, 200, 429]
