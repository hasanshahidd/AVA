"""Contract: FreeIPA / Red Hat IdM JSON-RPC (freeipa.readthedocs.io/en/latest/api/basic_usage.html).
POST /ipa/session/login_password (form user, password; Referer {server}/ipa) -> 200 + Set-Cookie ipa_session,
or 401 + X-IPA-Rejection-Reason. POST /ipa/session/json {method, params: [args, options], id} with the
cookie and Referer; an expired session is 401. user_find(pkey_only) lists uids, then `batch` of
user_show(all=True) fetches each user. On-prem: the adapter is pointed at the mock's base URL."""
import pytest

from grc.modules.connectors.providers.freeipa import FreeIpaDirectoryAdapter
from tests.contracts._directory_kit import assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock

USER, PASSWORD = "svc-caiva", "ipa-pass-1"
PEOPLE = {f"user{i}": {"uid": [f"user{i}"], "givenname": ["User"], "sn": [str(i)], "cn": [f"User {i}"],
                       "mail": [f"user{i}@bank.example"], "ipauniqueid": [f"uuid-{i}"],
                       "nsaccountlock": i == 104, "krbprincipalname": [f"user{i}@BANK.LOCAL"]}
          for i in range(105)}


@pytest.fixture()
def ipa(monkeypatch):
    st = {"sessions": [], "expired": set(), "expire_after_first_batch": False, "batches": 0, "fail": False}
    m = VendorMock()

    def login(r):
        if not r.headers.get("referer", "").endswith("/ipa"):
            return 400, b"Missing Referer"
        if (r.form.get("user"), r.form.get("password")) != (USER, PASSWORD):
            return 401, b"Unauthorized", {"X-IPA-Rejection-Reason": "invalid-password"}
        st["sessions"].append(f"MagBearerToken=s{len(st['sessions']) + 1}")
        return 200, b"", {"Set-Cookie": f"ipa_session={st['sessions'][-1]}; Path=/ipa; HttpOnly; SameSite=Lax"}

    def rpc(r):
        cookie = r.headers.get("cookie", "")
        sess = cookie.split("ipa_session=", 1)[1] if "ipa_session=" in cookie else None
        if sess not in st["sessions"] or sess in st["expired"]:
            return 401, b"Unauthorized"
        if not r.headers.get("referer", "").endswith("/ipa"):
            return 400, {"error": "Missing HTTP referer"}
        method, (args, opts) = r.json["method"], r.json["params"]
        meta = {"error": None, "id": r.json.get("id"), "principal": f"{USER}@BANK.LOCAL", "version": "4.11.1"}
        if method == "user_find":
            if not opts.get("pkey_only"):
                return {**meta, "result": None, "error": {"code": 3005, "name": "OptionError", "message": "expected pkey_only"}}
            uids = list(PEOPLE)[: opts.get("sizelimit") or None]
            return {**meta, "result": {"result": [{"uid": [u]} for u in uids], "count": len(uids),
                                       "truncated": False, "summary": f"{len(uids)} users matched"}}
        if method == "batch":
            if st["fail"]:
                return 500, b"Internal Server Error"
            st["batches"] += 1
            if len(args) > 100:
                return {**meta, "result": None, "error": {"code": 3009, "name": "ValidationError", "message": "too many"}}
            results = []
            for call in args:
                uid = call["params"][0][0]
                assert call["method"] == "user_show" and call["params"][1] == {"all": True}
                results.append({"result": PEOPLE[uid], "value": uid, "summary": None, "error": None})
            if st["expire_after_first_batch"] and st["batches"] == 1:
                st["expired"].update(st["sessions"])
            return {**meta, "result": {"count": len(results), "results": results}}
        return {**meta, "result": None, "error": {"code": 900, "name": "CommandError", "message": f"unknown command {method}"}}

    m.route("POST", "/ipa/session/login_password", form={"user": None, "password": None}, reply=login)
    m.route("POST", "/ipa/session/json", json={"method", "params"}, reply=rpc)
    base = m.start(monkeypatch)
    yield m, st, base
    m.stop()


def _a(base, password=PASSWORD):
    return FreeIpaDirectoryAdapter(console_url=base, credentials={"username": USER, "password": password}, config={})


def test_test_connection(ipa):
    *_, base = ipa
    assert _a(base).test_connection().success
    bad = _a(base, "wrong-pass").test_connection()
    assert_rejected_cleanly(bad, PASSWORD, "wrong-pass")
    assert "401: invalid-password" in bad.message


def test_users_batched_with_session_relogin(ipa):
    m, st, base = ipa
    st["expire_after_first_batch"] = True
    users = by_id(_a(base).fetch_users())
    assert len(users) == 105
    assert_user(users["uuid-7"], email="user7@bank.example", name="User 7", username="user7")
    assert users["uuid-104"].active is False
    assert len(st["sessions"]) == 2 and st["batches"] == 2  # second batch re-logged in once


def test_server_error_is_clean(ipa):
    _, st, base = ipa
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"batch failed \(500\)") as exc:
        _a(base).fetch_users()
    assert PASSWORD not in str(exc.value)


def test_rpc_error_surfaces_cleanly(ipa, monkeypatch):
    *_, base = ipa
    a = _a(base)
    with pytest.raises(RuntimeError, match="CommandError"):
        a._rpc("no_such_command", [], {})
