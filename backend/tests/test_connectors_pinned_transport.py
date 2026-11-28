"""Every connector adapter's network access goes through url_guard at use time, and the
connection is pinned to the address that was checked (no DNS rebinding), with SNI / Host
left as the host name. Real sockets on 127.0.0.1 only; DNS is faked via url_guard._resolve."""
import os
import pathlib
import re
import smtplib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("SESSION_SECRET", "test-pinned-transport")

import pytest
import urllib3.connection

from grc.modules.connectors import guarded_http, url_guard
from grc.modules.connectors.providers import smtp_email

PUBLIC = "93.184.216.34"
PROVIDERS = pathlib.Path(url_guard.__file__).parent / "providers"


@pytest.fixture()
def server():
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            seen.append(self.headers.get("Host"))
            if self.path == "/bounce":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], seen
    srv.shutdown()


@pytest.fixture()
def dns(monkeypatch):
    """name -> list of answers; each lookup pops the next answer (the last one repeats)."""
    table, lookups = {}, []

    def resolve(host, port):
        lookups.append(host)
        if host in table:
            answers = table[host]
            return answers.pop(0) if len(answers) > 1 else answers[0]
        return [host]  # IP literals resolve to themselves
    monkeypatch.setattr(url_guard, "_resolve", resolve)
    monkeypatch.delenv(url_guard.ALLOW_ENV, raising=False)
    return table, lookups


def test_loopback_is_refused_unless_allow_listed(server, dns, monkeypatch):
    port, seen = server
    with pytest.raises(url_guard.UnsafeURL):
        guarded_http.get(f"http://127.0.0.1:{port}/x", timeout=5)
    assert seen == []  # refused before any byte was sent
    monkeypatch.setenv(url_guard.ALLOW_ENV, "127.0.0.1")
    assert guarded_http.get(f"http://127.0.0.1:{port}/x", timeout=5).json() == {"ok": True}


def test_connection_goes_to_the_checked_address_and_keeps_the_host_name(server, dns, monkeypatch):
    port, seen = server
    table, lookups = dns
    table["itsm.bank.example"] = [["127.0.0.1"]]
    monkeypatch.setenv(url_guard.ALLOW_ENV, "itsm.bank.example")
    resp = guarded_http.Session().get(f"http://itsm.bank.example:{port}/api", timeout=5)
    assert resp.status_code == 200
    assert seen == [f"itsm.bank.example:{port}"]  # Host header is the name, not the pinned IP
    assert lookups.count("itsm.bank.example") == 2  # pre-send check + the one connect-time resolve


def test_dns_rebinding_between_check_and_connect_is_refused(dns, monkeypatch):
    table, _ = dns
    table["rebind.example"] = [[PUBLIC], ["127.0.0.1"]]  # public for the check, loopback at connect
    connected = []
    monkeypatch.setattr("urllib3.util.connection.create_connection",
                        lambda addr, *a, **k: connected.append(addr))
    with pytest.raises(guarded_http.ConnectionError, match="refused by the connector URL guard"):
        guarded_http.get("http://rebind.example/x", timeout=5)
    assert connected == []  # never dialled the rebound address


def test_https_sni_is_the_host_name_while_the_socket_is_pinned(dns, monkeypatch):
    table, _ = dns
    table["siem.example"] = [[PUBLIC]]
    dialled, sni = [], []

    class Sock:
        def close(self):
            pass

        def settimeout(self, _t):
            pass

    monkeypatch.setattr("urllib3.util.connection.create_connection",
                        lambda addr, *a, **k: dialled.append(addr) or Sock())

    def wrap(*a, **kw):
        sni.append(kw.get("server_hostname"))
        raise OSError("stop after the TLS setup is captured")
    monkeypatch.setattr(urllib3.connection, "_ssl_wrap_socket_and_match_hostname", wrap)
    with pytest.raises(guarded_http.RequestException):
        guarded_http.get("https://siem.example/api", timeout=5)
    assert dialled[0] == (PUBLIC, 443) and sni[0] == "siem.example"


def test_redirect_to_metadata_is_refused_at_connect(server, dns, monkeypatch):
    port, _ = server
    monkeypatch.setenv(url_guard.ALLOW_ENV, "127.0.0.1")
    with pytest.raises(guarded_http.ConnectionError, match="link-local"):
        guarded_http.get(f"http://127.0.0.1:{port}/bounce", timeout=5)  # follows the 302, refused


@pytest.mark.parametrize("ip", ["168.63.129.16", "100.100.100.200", "fd00:ec2::254", "192.0.0.192"])
def test_cloud_metadata_addresses_are_refused_even_when_allow_listed(dns, monkeypatch, ip):
    monkeypatch.setenv(url_guard.ALLOW_ENV, ip)
    assert url_guard.refusal(ip, allow_private=True)


def test_smtp_connects_through_the_pinned_guard(dns):
    table, _ = dns
    table["smtp.rebind.example"] = [["127.0.0.1"]]
    with pytest.raises(url_guard.UnsafeURL):
        smtp_email._PinnedSMTP("smtp.rebind.example", 587, timeout=5)
    assert issubclass(smtp_email._PinnedSMTPSSL, smtplib.SMTP_SSL)


def test_no_adapter_bypasses_the_guarded_layer():
    """Static check: no provider talks to the network except through guarded_http / url_guard.
    metasploit_rpc is AVA's own msfrpcd on the platform host (env-configured), not a customer URL."""
    bypass = re.compile(r"^\s*(import requests\b|from requests\b|import httpx|import urllib\.request"
                        r"|from urllib\.request|import http\.client|import aiohttp)|socket\.create_connection"
                        r"|smtplib\.SMTP(_SSL)?\(", re.M)
    offenders = [p.name for p in PROVIDERS.glob("*.py")
                 if p.name != "metasploit_rpc.py" and bypass.search(p.read_text(encoding="utf-8"))]
    assert offenders == []
