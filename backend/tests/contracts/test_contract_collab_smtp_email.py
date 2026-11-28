"""Contract: SMTP submission (RFC 5321 + RFC 3207 STARTTLS + RFC 4954 AUTH) against a real local
SMTP server speaking the wire protocol, reached through the adapter's url_guard-pinned SMTP classes.
The server is strict like a submission relay: AUTH is only offered after STARTTLS (538 otherwise),
MAIL needs a successful AUTH (530), bad credentials get 535, a refused recipient gets 550.
iCalendar invites must arrive as text/calendar; method=REQUEST (RFC 6047)."""
import base64
import datetime as _dt
import email
import os
import socketserver
import ssl
import threading

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from grc.modules.connectors import url_guard
from grc.modules.connectors.base import CollabMessage, MeetingRequest
from grc.modules.connectors.providers.smtp_email import SmtpEmailAdapter

USER, PASSWORD = "caiva@bank.example", "smtp-SECRET"
MSG = CollabMessage(title="Critical CVE", body_markdown="Patch <web01>", link_url="https://caiva.example/v/7")


def _tls_context(tmp_path) -> ssl.SSLContext:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "smtp.test")])
    now = _dt.datetime.now(_dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - _dt.timedelta(days=1)).not_valid_after(now + _dt.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    pem = tmp_path / "smtp.pem"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(pem))
    return ctx


class _Smtp(socketserver.StreamRequestHandler):
    def reply(self, line):
        self.wfile.write(line.encode() + b"\r\n")
        self.wfile.flush()

    def _ask(self, prompt):
        self.reply(prompt)
        return base64.b64decode(self.rfile.readline().strip()).decode()

    def handle(self):  # noqa: C901 — one SMTP state machine
        srv, tls, authed, rcpts, mail_from = self.server, False, False, [], None
        self.reply("220 smtp.test ESMTP ready")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode().rstrip("\r\n")
            verb = line.split(" ", 1)[0].upper()
            arg = line[len(verb):].strip()
            srv.log.append(verb)
            if verb == "EHLO":
                ext = ["250-smtp.test", "250-SIZE 10485760", "250-8BITMIME"]
                ext.append("250 AUTH PLAIN LOGIN" if tls else "250 STARTTLS")
                for e in ext:
                    self.reply(e)
            elif verb == "STARTTLS" and not tls:
                self.reply("220 2.0.0 Ready to start TLS")
                self.connection = srv.tls.wrap_socket(self.connection, server_side=True)
                self.rfile, self.wfile = self.connection.makefile("rb"), self.connection.makefile("wb")
                tls = True
            elif verb == "AUTH":
                if not tls:
                    self.reply("538 5.7.11 Encryption required for requested authentication mechanism")
                    continue
                mech, _, initial = arg.partition(" ")
                if mech.upper() == "PLAIN":
                    _, user, pwd = base64.b64decode(initial).decode().split("\0")
                elif mech.upper() == "LOGIN":  # smtplib falls back to LOGIN after a refused PLAIN
                    user = base64.b64decode(initial).decode() if initial else self._ask("334 VXNlcm5hbWU6")
                    pwd = self._ask("334 UGFzc3dvcmQ6")
                else:
                    self.reply("504 5.5.4 Unrecognized authentication type")
                    continue
                authed = (user, pwd) == (USER, PASSWORD)
                self.reply("235 2.7.0 Authentication successful" if authed else "535 5.7.8 Authentication credentials invalid")
            elif verb == "MAIL":
                if srv.require_auth and not authed:
                    self.reply("530 5.7.0 Authentication required")
                    continue
                mail_from, rcpts = arg, []
                self.reply("250 2.1.0 OK")
            elif verb == "RCPT":
                to = arg.split(":", 1)[1].strip("<> ")
                if not to.endswith("@bank.example"):
                    self.reply("550 5.7.1 Relaying denied")
                    continue
                rcpts.append(to)
                self.reply("250 2.1.5 OK")
            elif verb == "DATA":
                if not rcpts:
                    self.reply("554 5.5.1 No valid recipients")
                    continue
                self.reply("354 End data with <CR><LF>.<CR><LF>")
                body = b""
                while (chunk := self.rfile.readline()) not in (b".\r\n", b""):
                    body += chunk[1:] if chunk.startswith(b"..") else chunk
                srv.delivered.append({"from": mail_from, "to": rcpts, "msg": email.message_from_bytes(body)})
                self.reply("250 2.0.0 Queued")
            elif verb in ("NOOP", "RSET"):
                self.reply("250 2.0.0 OK")
            elif verb == "QUIT":
                self.reply("221 2.0.0 Bye")
                return
            else:
                self.reply("502 5.5.2 Command not recognized")


@pytest.fixture()
def smtp(monkeypatch, tmp_path):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Smtp)
    srv.daemon_threads = True
    srv.tls, srv.log, srv.delivered, srv.require_auth = _tls_context(tmp_path), [], [], True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv(url_guard.ALLOW_ENV, "127.0.0.1")  # the on-prem relay allow-list
    yield srv
    srv.shutdown()
    srv.server_close()


def _a(srv, password=PASSWORD, user=USER, **cfg):
    config = {"smtp_host": "127.0.0.1", "smtp_port": str(srv.server_address[1]), "security": "starttls",
              "from_address": "caiva-alerts@bank.example", **cfg}
    creds = {"username": user, "password": password} if user else {}
    return SmtpEmailAdapter(console_url=None, credentials=creds, config=config, verify_ssl=False)  # self-signed test cert


def test_test_connection_starttls_then_auth(smtp):
    r = _a(smtp).test_connection()
    assert r.success and r.details["security"] == "starttls"
    assert smtp.log[:4] == ["EHLO", "STARTTLS", "EHLO", "AUTH"] and smtp.log[-2:] == ["NOOP", "QUIT"]
    bad = _a(smtp, password="wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (535)" in bad.message and "wrong-SECRET" not in bad.message


def test_alert_and_ical_invite_delivered(smtp):
    a = _a(smtp)
    msg_id = a.send_message("ciso@bank.example, cro@bank.example", MSG)
    got = smtp.delivered[0]
    assert got["to"] == ["ciso@bank.example", "cro@bank.example"] and got["msg"]["Message-ID"] == msg_id
    html = next(p for p in got["msg"].walk() if p.get_content_type() == "text/html").get_payload(decode=True).decode()
    assert "Patch &lt;web01&gt;" in html and 'href="https://caiva.example/v/7"' in html
    out = a.schedule_meeting(MeetingRequest(subject="Risk committee", body="Q4", duration_minutes=45,
                                            start_at=_dt.datetime(2026, 12, 1, 9, 0, tzinfo=_dt.timezone.utc),
                                            attendee_emails=["cro@bank.example"]))
    cal = next(p for p in smtp.delivered[1]["msg"].walk() if p.get_content_type() == "text/calendar")
    ics = cal.get_payload(decode=True).decode()
    assert cal.get_param("method") == "REQUEST" and f"UID:{out['meeting_id']}" in ics
    assert "DTSTART:20261201T090000Z" in ics and "DTEND:20261201T094500Z" in ics


def test_unauthenticated_relay_and_plaintext_password_refused(smtp):
    smtp.require_auth = False
    assert _a(smtp, user=None, security="none").send_message("ops@bank.example", MSG)
    assert "STARTTLS" not in smtp.log and "AUTH" not in smtp.log
    r = _a(smtp, security="none").test_connection()
    assert not r.success and "without TLS" in r.message and PASSWORD not in r.message


def test_refused_recipient_is_a_clean_error(smtp):
    with pytest.raises(RuntimeError, match="send failed"):
        _a(smtp).send_message("someone@elsewhere.example", MSG)
