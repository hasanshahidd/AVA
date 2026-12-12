"""Contract: Auth0 Management API v2 users (auth0.com/docs/api/management/v2/users/get-users).
Token: POST {domain}/oauth/token JSON {grant_type: client_credentials, client_id, client_secret,
audience: {domain}/api/v2/}. GET {domain}/api/v2/users?per_page<=100&page= -> [user], page-numbered
(Auth0 serves at most 1,000 users this way).
Every user: POST {domain}/api/v2/jobs/users-exports JSON {format: json, fields: [{name}]} -> job
{id, status: pending}; GET {domain}/api/v2/jobs/{id} -> {status: completed, location: <pre-signed
https URL>}; the location serves gzipped NDJSON (one user per line)
(auth0.com/docs/manage-users/user-migration/bulk-user-exports)."""
import gzip
import json

import pytest

from grc.modules.connectors.providers import directories

from grc.modules.connectors.providers.directories import Auth0DirectoryAdapter
from tests.contracts._directory_kit import Tokens, assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock

DOMAIN, CID, SECRET = "https://bank.eu.auth0.com", "a0-cid", "a0-secret-1"
PEOPLE = [{"user_id": f"auth0|{i}", "email": f"user{i}@bank.example", "name": f"User {i}",
           "nickname": f"user{i}", "blocked": i == 120} for i in range(121)]
EXPORTED = [{"user_id": f"auth0|{i}", "email": f"user{i}@bank.example", "name": f"User {i}",
             "nickname": f"user{i}", **({"blocked": True} if i == 1400 else {})} for i in range(1500)]
DOWNLOAD_HOST = "exports.auth0-files.example"


@pytest.fixture()
def auth0(monkeypatch):
    tokens, st = Tokens(), {"expire_after_page1": False, "fail": False, "export": "ok", "polls": 0}
    m = VendorMock("bank.eu.auth0.com", DOWNLOAD_HOST)
    monkeypatch.setattr(directories.time, "sleep", lambda s: st.setdefault("slept", []).append(s))

    def token(r):
        b = r.json
        if (b.get("client_id"), b.get("client_secret")) != (CID, SECRET):
            return 401, {"error": "access_denied", "error_description": "Unauthorized"}
        if b.get("grant_type") != "client_credentials" or b.get("audience") != f"{DOMAIN}/api/v2/":
            return 403, {"error": "access_denied", "error_description": "Service not enabled within domain"}
        return tokens.issue(ttl=86400)

    def users(r):
        if not tokens.ok(r):
            return 401, {"statusCode": 401, "error": "Unauthorized", "message": "Expired token received for JSON Web Token validation"}
        if st["fail"]:
            return 500, {"statusCode": 500, "error": "Internal Server Error"}
        per, page = int(r.query.get("per_page") or 50), int(r.query.get("page") or 0)
        if per > 100:
            return 400, {"statusCode": 400, "error": "Bad Request", "message": "per_page must be <= 100"}
        if st["expire_after_page1"] and page == 0:
            tokens.expire_all()
        return PEOPLE[page * per:(page + 1) * per]

    def export(r):
        if not tokens.ok(r):
            return 401, {"statusCode": 401, "error": "Unauthorized"}
        if st["fail"]:
            return 500, {"statusCode": 500, "error": "Internal Server Error"}
        if st["export"] == "no_scope":
            return 403, {"statusCode": 403, "error": "Forbidden", "message": "Insufficient scope, expected: read:users"}
        if r.json.get("format") != "json" or not all(isinstance(f, dict) and f.get("name") for f in r.json["fields"]):
            return 400, {"statusCode": 400, "error": "Bad Request"}
        st["fields"] = [f["name"] for f in r.json["fields"]]
        return 201, {"id": "job_abc123", "type": "users_export", "status": "pending", "format": "json"}

    def job(r):
        if not tokens.ok(r):
            return 401, {"statusCode": 401, "error": "Unauthorized"}
        st["polls"] += 1
        if st["export"] == "failed":
            return {"id": "job_abc123", "status": "failed"}
        if st["export"] == "stuck" or st["polls"] < 3:
            return {"id": "job_abc123", "status": "processing"}
        return {"id": "job_abc123", "status": "completed",
                "location": f"https://{DOWNLOAD_HOST}/job_abc123/bank.json.gz?X-Amz-Signature=sig"}

    def download(r):
        if "authorization" in r.headers:
            return 400, {"error": "pre-signed URL: no Authorization header"}
        return 200, gzip.compress("\n".join(json.dumps(u) for u in EXPORTED).encode()), \
            {"Content-Type": "application/gzip"}

    m.route("POST", "/oauth/token", json={"grant_type", "client_id", "client_secret", "audience"}, reply=token)
    m.route("POST", "/api/v2/jobs/users-exports", json={"format", "fields"}, reply=export)
    m.route("GET", "/api/v2/jobs/job_abc123", reply=job)
    m.route("GET", "/job_abc123/bank.json.gz", reply=download)
    m.route("GET", "/api/v2/users", query={"per_page", "page", "include_totals", "q", "search_engine", "sort"},
            reply=users)
    m.start(monkeypatch)
    yield m, tokens, st
    m.stop()


def _a(secret=SECRET):
    return Auth0DirectoryAdapter(console_url=DOMAIN, credentials={"client_id": CID, "client_secret": secret},
                                 config={})


def test_test_connection(auth0):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-secret").test_connection(), SECRET, "wrong-secret")


def test_every_user_through_the_export_job(auth0):
    m, _, st = auth0
    a = _a()
    users = by_id(a.fetch_users())
    assert len(users) == 1500 and a.truncated is False          # past the list API's 1,000
    assert_user(users["auth0|7"], email="user7@bank.example", name="User 7", username="user7")
    assert users["auth0|1400"].active is False and users["auth0|1399"].active is True
    assert {"user_id", "email", "name", "blocked"} <= set(st["fields"])
    assert st["slept"] == [2, 4, 8] and not m.requests_to("/api/v2/users")


@pytest.mark.parametrize("mode", ["no_scope", "failed", "stuck"])
def test_export_trouble_falls_back_to_first_1000_marked_incomplete(auth0, mode):
    m, tokens, st = auth0
    st["export"], st["expire_after_page1"] = mode, True
    a = _a()
    users = by_id(a.fetch_users())
    assert len(users) == 121 and a.truncated is True             # nobody deactivated for being missing
    assert users["auth0|120"].active is False
    if mode == "stuck":                                          # bounded wait, never past the cap
        assert sum(st["slept"]) <= directories.Auth0DirectoryAdapter.EXPORT_MAX_WAIT + 30
        assert max(st["slept"]) == directories.Auth0DirectoryAdapter.EXPORT_MAX_POLL
    assert len(tokens.issued) == 2                               # list paging still re-authenticates


def test_server_error_is_clean(auth0):
    _, _, st = auth0
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a().fetch_users()
    assert SECRET not in str(exc.value)
