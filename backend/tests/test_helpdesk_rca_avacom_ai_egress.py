"""Avacom's own test, ported unchanged but for imports (avacom tests/test_ai_egress.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""Where a tenant's AI client may connect: checked at every connection, never by a redirect, with
nothing from the server's environment. A local stand-in model plays the bank's own service."""

import ipaddress
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from grc.modules.helpdesk_native.rca.ai import client as ai_client
from grc.modules.helpdesk_native.rca.ai import egress
from grc.modules.helpdesk_native.rca.ai import settings as ai_settings

KEY = "sk-tenant-0123456789abcdefWXYZ"  # made up
LOOPBACK_ALLOWED = "127.0.0.1/32,::1/128"


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch):
    monkeypatch.delenv(egress.ALLOWED_NETWORKS_ENV, raising=False)


@pytest.mark.parametrize("address", [
    "169.254.169.254", "169.254.170.2", "fe80::1", "fd00:ec2::254", "168.63.129.16", "100.100.100.200",
    "192.0.0.192", "::ffff:169.254.169.254", "64:ff9b::a9fe:a9fe", "2002:a9fe:a9fe::1", "127.0.0.1", "127.1.2.3",
    "::1", "::ffff:127.0.0.1", "0.0.0.0", "0.1.2.3", "::", "224.0.0.1", "240.0.0.1", "ff02::1",
])
def test_these_addresses_are_never_reached(address):
    assert egress.refused(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", [
    "10.20.0.15", "172.16.4.2", "192.168.10.5", "fd12:3456:789a::1", "100.64.3.4", "8.8.8.8", "2001:4860::8888"])
def test_a_banks_own_and_public_addresses_are_reached(address):
    assert egress.refused(ipaddress.ip_address(address)) is None


def test_the_server_may_allow_loopback_and_nothing_more(monkeypatch):
    monkeypatch.setenv(egress.ALLOWED_NETWORKS_ENV, "127.0.0.1/32, ::1/128, 169.254.0.0/16, not-a-network")
    assert egress.refused(ipaddress.ip_address("127.0.0.1")) is None
    assert egress.refused(ipaddress.ip_address("::1")) is None
    assert egress.refused(ipaddress.ip_address("127.0.0.2"))  # not listed
    assert egress.refused(ipaddress.ip_address("169.254.169.254"))  # metadata, whatever the list says


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="Windows' resolver does not read these forms")
@pytest.mark.parametrize("host", ["0xa9fea9fe", "2852039166", "0251.0376.0251.0376", "169.254.43518", "0x7f.1"])
def test_an_address_written_another_way_is_refused_when_connecting(host):
    with pytest.raises(egress.AddressRefused):
        egress.checked(host, 80)


def _resolves_to(monkeypatch, *addresses):
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host != "model.bank.example":
            return real(host, port, *args, **kwargs)
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port))
                for a in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def test_every_address_a_name_resolves_to_is_checked(monkeypatch):
    _resolves_to(monkeypatch, "10.20.0.15", "169.254.169.254")  # a name such as 169.254.169.254.nip.io
    with pytest.raises(egress.AddressRefused, match="link-local or cloud metadata"):
        egress.checked("model.bank.example", 443)
    _resolves_to(monkeypatch, "10.20.0.15", "fd12::7")
    assert egress.checked("model.bank.example", 443) == "10.20.0.15"


# --- a stand-in for the bank's model ------------------------------------------------------------------
class _Model(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        self.server.seen.append((self.path, {name.lower(): value for name, value in self.headers.items()}))
        if self.path.startswith("/redirect/"):
            return self._send(307, b"", {"location": f"http://127.0.0.1:{self.server.server_port}/v1/chat/completions"})
        if self.path.startswith("/html/"):
            return self._send(502, b"<html>intranet login page</html>", {"content-type": "text/html"})
        if self.path.startswith("/missing/"):
            error = {"error": {"message": "The model nope does not exist", "type": "invalid_request_error"}}
            return self._send(404, json.dumps(error).encode(), {"content-type": "application/json"})
        answer = {"id": "c1", "object": "chat.completion", "created": 1, "model": "llama3.1:70b",
                  "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}]}
        return self._send(200, json.dumps(answer).encode(), {"content-type": "application/json"})

    def _send(self, status, body, headers):
        self.send_response(status)
        for name, value in {**headers, "content-length": str(len(body))}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def model():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _client(base_url, api_key=KEY):
    settings = ai_settings.entered("openai_compatible", "llama3.1:70b", base_url, allow_http=True)
    return ai_client.Connection(ai_client.build(settings, api_key, timeout=5, max_retries=0), settings.model, "tenant")


def test_the_banks_model_on_this_server_is_reached_once_allowed(model, monkeypatch):
    monkeypatch.setenv(egress.ALLOWED_NETWORKS_ENV, LOOPBACK_ALLOWED)
    monkeypatch.setenv("OPENAI_ORG_ID", "org-of-the-server")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-of-the-server")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.server.example:3128")  # not used for a tenant's service
    result = ai_client.check(_client(f"http://127.0.0.1:{model.server_port}/v1"))
    assert result["ok"] is True and result["model"] == "llama3.1:70b"
    [(path, headers)] = model.seen
    assert path == "/v1/chat/completions" and headers["authorization"] == f"Bearer {KEY}"
    assert "openai-organization" not in headers and "openai-project" not in headers


def test_without_the_servers_permission_loopback_is_never_reached(model, monkeypatch):
    with pytest.raises(ai_settings.InvalidSettings, match="loopback"):
        ai_settings.entered("openai_compatible", "m", f"http://127.0.0.1:{model.server_port}/v1", allow_http=True)
    _resolves_to(monkeypatch, "127.0.0.1")  # a name that resolves there later
    result = ai_client.check(_client(f"http://model.bank.example:{model.server_port}/v1"))
    assert result["ok"] is False and "AVACOM may not connect to this address" in result["message"]
    assert "loopback" in result["message"] and model.seen == []


def test_a_name_is_checked_and_connected_to_as_resolved(model, monkeypatch):
    monkeypatch.setenv(egress.ALLOWED_NETWORKS_ENV, LOOPBACK_ALLOWED)
    _resolves_to(monkeypatch, "127.0.0.1")
    assert ai_client.check(_client(f"http://model.bank.example:{model.server_port}/v1"))["ok"] is True
    [(_, headers)] = model.seen
    assert headers["host"] == f"model.bank.example:{model.server_port}"


def test_a_redirect_is_refused(model, monkeypatch):
    monkeypatch.setenv(egress.ALLOWED_NETWORKS_ENV, LOOPBACK_ALLOWED)
    result = ai_client.check(_client(f"http://127.0.0.1:{model.server_port}/redirect/v1"))
    assert result == {"ok": False, "message": ai_client.GENERIC, "model": "llama3.1:70b", "latency_ms": None}
    assert [path for path, _ in model.seen] == ["/redirect/v1/chat/completions"]  # its target was never asked


def test_only_an_openai_shaped_error_is_described(model, monkeypatch):
    monkeypatch.setenv(egress.ALLOWED_NETWORKS_ENV, LOOPBACK_ALLOWED)
    page = ai_client.check(_client(f"http://127.0.0.1:{model.server_port}/html/v1"))
    assert page["message"] == ai_client.GENERIC and "intranet" not in json.dumps(page)
    missing = ai_client.check(_client(f"http://127.0.0.1:{model.server_port}/missing/v1"))
    assert missing["message"] == "The service has no such model or deployment (404): The model nope does not exist"


def test_nothing_listening_looks_like_any_other_failure(monkeypatch):
    monkeypatch.setenv(egress.ALLOWED_NETWORKS_ENV, LOOPBACK_ALLOWED)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # closed again before the test connects
    assert ai_client.check(_client(f"http://127.0.0.1:{port}/v1"))["message"] == ai_client.GENERIC


def test_an_azure_client_carries_nothing_from_the_servers_environment(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_AD_TOKEN", "ad-token-of-the-server")
    monkeypatch.setenv("OPENAI_ORG_ID", "org-of-the-server")
    azure = ai_client.build(ai_settings.entered("azure_openai", "rca", "https://bank-ai.openai.azure.com"), KEY)
    assert azure._get_azure_ad_token() is None and azure.organization is None and azure.project is None
    assert azure._client.follow_redirects is False and azure._client.trust_env is False
