"""GCP onboarding (F14): the connect-wizard preflight, the stored key resolving back for the collector, and the
OS label. No network: google-auth's credentials / session / exceptions are fake modules."""
import json
import sys
import types
from types import SimpleNamespace as NS

import pytest

from grc.crypto import decrypt_secret, encrypt_secret
from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
from grc.modules.compliance_plugins.services.os_detector import detect_for_runner_full
from grc.modules.compliance_plugins.services.preflight import preflight_check

KEY = {"type": "service_account", "project_id": "p1", "private_key": "-----BEGIN PRIVATE KEY-----\nx\n",
       "client_email": "caiva@p1.iam.gserviceaccount.com"}
KEY_JSON = json.dumps(KEY)


class RefreshError(Exception):
    pass


class TransportError(Exception):
    pass


class Resp:
    def __init__(self, code, message=""):
        self.status_code, self.message = code, message

    def json(self):
        return {"error": {"message": self.message}} if self.message else {}


def fake_google(monkeypatch, *, project=200, vertex=200, vertex_msg="", refresh_error=None):
    """google-auth stand-ins; returns the list of URLs the session GETs."""
    calls = []

    class Credentials:
        @classmethod
        def from_service_account_info(cls, info, scopes=None):
            assert scopes == ["https://www.googleapis.com/auth/cloud-platform"]
            return cls()

        def refresh(self, request):
            if refresh_error:
                raise refresh_error

    class AuthorizedSession:
        def __init__(self, creds):
            pass

        def get(self, url, timeout=None):
            calls.append(url)
            if "cloudresourcemanager" in url:
                return Resp(project, "Permission denied" if project == 403 else "")
            return Resp(vertex, vertex_msg)

    sa = types.ModuleType("google.oauth2.service_account")
    sa.Credentials = Credentials
    oauth2 = types.ModuleType("google.oauth2")
    oauth2.service_account = sa
    req = types.ModuleType("google.auth.transport.requests")
    req.AuthorizedSession, req.Request = AuthorizedSession, object
    exc = types.ModuleType("google.auth.exceptions")
    exc.RefreshError, exc.TransportError = RefreshError, TransportError
    for name, mod in (("google.oauth2", oauth2), ("google.oauth2.service_account", sa),
                      ("google.auth.transport.requests", req), ("google.auth.exceptions", exc)):
        monkeypatch.setitem(sys.modules, name, mod)
    return calls


def _pf(**creds):
    return preflight_check("gcp_readonly", {"gcp_service_account_json": KEY_JSON, **creds})


def test_ok_reads_the_project_and_one_vertex_page_with_the_key_s_project(monkeypatch):
    calls = fake_google(monkeypatch)
    r = _pf()
    assert (r.ok, r.code, r.identity) == (True, "ok", KEY["client_email"])
    assert calls[0].endswith("/v1/projects/p1") and "/projects/p1/locations/us-central1/endpoints?pageSize=1" in calls[1]
    assert len(calls) == 2                           # identity + one list call, nothing else


def test_project_id_typed_in_the_wizard_wins_over_the_key_file(monkeypatch):
    calls = fake_google(monkeypatch)
    assert _pf(gcp_project_id="other-proj").ok and calls[0].endswith("/projects/other-proj")


@pytest.mark.parametrize("raw", ["", "not json", json.dumps({"type": "authorized_user"}), json.dumps({**KEY, "private_key": ""})])
def test_not_a_service_account_key_is_a_config_error_before_any_call(monkeypatch, raw):
    calls = fake_google(monkeypatch)
    r = preflight_check("gcp_readonly", {"gcp_service_account_json": raw})
    assert (r.ok, r.code, calls) == (False, "config_error", [])


def test_deleted_key_is_auth_failed_and_no_network_is_unreachable(monkeypatch):
    fake_google(monkeypatch, refresh_error=RefreshError("invalid_grant: Invalid JWT Signature."))
    r = _pf()
    assert (r.ok, r.code) == (False, "auth_failed") and "create a new key" in r.detail
    fake_google(monkeypatch, refresh_error=TransportError("connection refused"))
    assert _pf().code == "network_unreachable"


def test_project_403_names_the_permission_and_the_viewer_grant(monkeypatch):
    fake_google(monkeypatch, project=403)
    r = _pf()
    assert (r.ok, r.code) == (False, "permission_denied")
    assert "resourcemanager.projects.get" in r.detail and "--role=roles/viewer" in r.detail
    assert f"serviceAccount:{KEY['client_email']}" in r.detail


def test_project_404_is_a_config_error(monkeypatch):
    fake_google(monkeypatch, project=404)
    assert _pf().code == "config_error"


def test_vertex_403_names_aiplatform_and_the_vertex_viewer_grant(monkeypatch):
    fake_google(monkeypatch, vertex=403, vertex_msg="Permission 'aiplatform.endpoints.list' denied")
    r = _pf()
    assert (r.ok, r.code) == (False, "permission_denied")
    assert "aiplatform.endpoints.list" in r.detail and "--role=roles/aiplatform.viewer" in r.detail


def test_vertex_api_disabled_still_connects_with_a_note(monkeypatch):
    fake_google(monkeypatch, vertex=403, vertex_msg="Vertex AI API has not been used in project p1 before or it is disabled.")
    r = _pf()
    assert r.ok and "not enabled" in r.detail


def test_google_auth_missing_is_a_config_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "google.oauth2", None)     # import -> ImportError
    r = _pf()
    assert (r.ok, r.code) == (False, "config_error") and "google-auth" in r.detail


def test_stored_key_is_encrypted_and_resolves_back_for_the_collector():
    stored = encrypt_secret(KEY_JSON)
    assert stored and stored != KEY_JSON and "PRIVATE KEY" not in stored
    conn = NS(integration_type="gcp_readonly", credential_env_prefix=None, console_url=None,
              credentials_extra_json={"gcp_project_id": "p1", "gcp_client_email": KEY["client_email"],
                                      "gcp_locations": "us-central1,europe-west4", "gcp_service_account_json": stored})
    creds = resolve_credentials_for_connection(conn)
    assert creds == {"gcp_service_account_json": KEY_JSON, "gcp_project_id": "p1",
                     "gcp_locations": "us-central1,europe-west4"}
    assert decrypt_secret(stored) == KEY_JSON


def test_gcp_project_os_label():
    assert detect_for_runner_full("gcp_readonly", {})[:3] == ("gcp", "GCP project (cloud)", "gcp-account")
