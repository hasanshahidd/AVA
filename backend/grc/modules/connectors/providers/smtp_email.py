"""Generic SMTP email adapter: alert emails and calendar invites through any
mail relay (Exchange, Postfix, SES, SendGrid SMTP and so on). Standard library only.

  * test_connection: connect → EHLO → STARTTLS (or implicit TLS) → AUTH (when a
    username is set) → NOOP → QUIT.
  * send_message: `channel_id` is one or more comma-separated recipient
    addresses; sends a plain-text + HTML alert.
  * schedule_meeting: sends an RFC 5545 iCalendar invite (METHOD:REQUEST,
    `text/calendar; method=REQUEST`) that any calendar client accepts. Returns
    the event UID as meeting_id. There is no join URL, because email is not a
    meeting platform.
  * list_recent_recordings: [] (email carries no recordings).
  * fetch_devices: the bank's own mail relay onto the inventory (read-only: connect, EHLO, STARTTLS, QUIT;
    no message is sent): the 220 greeting, the EHLO name and every ESMTP extension it advertises
    (RFC 5321 §4.1.1.1: SIZE, AUTH mechanisms, STARTTLS, PIPELINING, ...), the TLS protocol / cipher and the
    server certificate (subject, issuer, validity, SANs; only when the certificate is verified), and the
    address it answered from. A public mail service (Exchange Online, SES, SendGrid, ...) is not an asset.

Reference: RFC 5321 (SMTP), RFC 5545 (iCalendar), RFC 6047 (iMIP).
"""
from __future__ import annotations

import html
import smtplib
import ssl
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Dict, List, Optional

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, EndpointDevice, MeetingRequest
from .. import url_guard
from ..registry import ProviderField, ProviderMeta
from ._saas_http import probe

LABEL = "SMTP email"
SMTP_TIMEOUT = 30
_SECURITY = ("starttls", "ssl", "none")
# Public mail services: their hosts are the vendor's, not the bank's. shortcut: extend when a tenant uses another.
_CLOUD_RELAYS = (".office365.com", ".outlook.com", ".amazonaws.com", ".sendgrid.net", ".gmail.com", ".googlemail.com",
                 ".mailgun.org", ".sparkpostmail.com", ".postmarkapp.com", ".mandrillapp.com", ".mailjet.com",
                 ".sendinblue.com", ".brevo.com", ".zoho.com", ".zeptomail.com")


class _Greeting:
    """Keeps the server's 220 greeting (smtplib reads and drops it on connect)."""
    greeting = None

    def connect(self, host="localhost", port=0, source_address=None):
        self.greeting = super().connect(host, port, source_address)
        return self.greeting


class _PinnedSMTP(_Greeting, smtplib.SMTP):
    """Connects to a url_guard-checked address of the host (no DNS rebinding); STARTTLS
    still verifies the certificate against the host name."""

    def _get_socket(self, host, port, timeout):
        return url_guard.connect(host, port, timeout, source_address=self.source_address)


class _PinnedSMTPSSL(_Greeting, smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        sock = url_guard.connect(host, port, timeout, source_address=self.source_address)
        return self.context.wrap_socket(sock, server_hostname=self._host)


class SmtpEmailAdapter(CollabAdapter):
    provider = "smtp_email"

    # ─── Connection ─────────────────────────────────────────────────

    def _settings(self):
        host = (self.config.get("smtp_host") or "").strip()
        if not host:
            raise RuntimeError(f"{LABEL}: SMTP host is not configured")
        security = (self.config.get("security") or "starttls").strip().lower()
        if security not in _SECURITY:
            raise RuntimeError(f"{LABEL}: security must be one of {', '.join(_SECURITY)}")
        default_port = 465 if security == "ssl" else 587
        try:
            port = int(self.config.get("smtp_port") or default_port)
        except (TypeError, ValueError):
            raise RuntimeError(f"{LABEL}: SMTP port must be a number")
        return host, port, security

    def _tls(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        if not self.verify_ssl:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _open(self) -> smtplib.SMTP:
        host, port, security = self._settings()
        if security == "none" and self.credentials.get("username"):
            raise RuntimeError(f"{LABEL}: refusing to send the password without TLS; use starttls or ssl, "
                               "or clear the username for an unauthenticated internal relay")
        try:
            if security == "ssl":
                smtp = _PinnedSMTPSSL(host, port, timeout=SMTP_TIMEOUT, context=self._tls())
            else:
                smtp = _PinnedSMTP(host, port, timeout=SMTP_TIMEOUT)
            smtp.ehlo()
            if security == "starttls":
                smtp.starttls(context=self._tls())
                smtp.ehlo()
            user = self.credentials.get("username")
            if user:
                smtp.login(user, self.credentials.get("password") or "")
            return smtp
        except smtplib.SMTPAuthenticationError as exc:
            raise RuntimeError(f"{LABEL}: authentication rejected ({exc.smtp_code}) — check the username and password") from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise RuntimeError(f"{LABEL}: cannot connect to {host}:{port} ({type(exc).__name__})") from exc

    def _sender(self) -> str:
        sender = (self.config.get("from_address") or "").strip()
        if not sender or "@" not in sender:
            raise RuntimeError(f"{LABEL}: a valid From address is not configured")
        return sender

    def _send(self, msg: EmailMessage, recipients: List[str]) -> None:
        smtp = self._open()
        try:
            smtp.send_message(msg, to_addrs=recipients)
        except smtplib.SMTPException as exc:
            raise RuntimeError(f"{LABEL}: send failed ({type(exc).__name__}: {exc})") from exc
        finally:
            try:
                smtp.quit()
            except Exception:  # noqa: BLE001 — best-effort close
                pass

    # ─── BaseConnectorAdapter ───────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        def run():
            smtp = self._open()
            try:
                code, _ = smtp.noop()
                if code != 250:
                    raise RuntimeError(f"{LABEL}: NOOP returned {code}")
            finally:
                try:
                    smtp.quit()
                except Exception:  # noqa: BLE001
                    pass
            host, port, security = self._settings()
            return None, {"host": host, "port": port, "security": security}
        return probe(LABEL, run, "Connected to the SMTP server.")

    # ─── CollabAdapter ──────────────────────────────────────────────

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        to = _recipients(channel_id or self.config.get("default_recipients"))
        msg = self._base_message(message.title, to)
        text = message.body_markdown + (f"\n\n{message.link_url}" if message.link_url else "")
        msg.set_content(text)
        body = f"<h2>{html.escape(message.title)}</h2><p>{html.escape(message.body_markdown)}</p>"
        if message.link_url:
            body += f'<p><a href="{html.escape(message.link_url, quote=True)}">View in CAIVA</a></p>'
        msg.add_alternative(body, subtype="html")
        self._send(msg, to)
        return msg["Message-ID"]

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        to = _recipients(",".join(request.attendee_emails or []))
        uid = f"{uuid.uuid4()}@caiva"
        ics = build_invite(uid=uid, organizer=self._sender(), attendees=to, subject=request.subject,
                           description=request.body or "", start=request.start_at,
                           minutes=request.duration_minutes)
        msg = self._base_message(request.subject, to)
        msg.set_content(f"{request.subject}\n\n{request.body or ''}")
        msg.add_alternative(ics, subtype="calendar", params={"method": "REQUEST"})
        self._send(msg, to)
        return {"join_url": None, "meeting_id": uid, "raw": {"ics": ics}}

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return []  # email carries no recordings

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """The configured relay as one asset, with what it tells any client that connects."""
        host, port, security = self._settings()
        if ("." + host.lower()).endswith(_CLOUD_RELAYS):
            return []
        smtp = self._open()
        try:
            record = _relay_record(smtp, port, security)
        finally:
            try:
                smtp.quit()
            except Exception:  # noqa: BLE001 — best-effort close
                pass
        return [EndpointDevice(device_id=f"{host.lower()}:{port}", host_name=host.lower(),
                               ip_address=record.pop("peer_ip", None), agent_status="online", raw=record)]

    def _base_message(self, subject: str, to: List[str]) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = " ".join((subject or "").split())[:250]  # no CR/LF header injection
        msg["From"] = self._sender()
        msg["To"] = ", ".join(to)
        msg["Date"] = formatdate(localtime=False)
        msg["Message-ID"] = make_msgid(domain=self._sender().rsplit("@", 1)[-1])
        return msg


def _relay_record(smtp: smtplib.SMTP, port: int, security: str) -> Dict[str, Any]:
    text = lambda b: (b or b"").decode("utf-8", "replace").strip()  # noqa: E731
    greeting = getattr(smtp, "greeting", None) or (None, b"")
    sock = smtp.sock
    record: Dict[str, Any] = {
        "port": port, "security": security, "banner": text(greeting[1]),
        "ehlo_name": text(smtp.ehlo_resp).splitlines()[0] if smtp.ehlo_resp else None,
        "esmtp_features": dict(smtp.esmtp_features), "extensions": sorted(smtp.esmtp_features),
        "auth_mechanisms": sorted((smtp.esmtp_features.get("auth") or "").split()),
        "encrypted": isinstance(sock, ssl.SSLSocket),
    }
    try:
        record["peer_ip"] = sock.getpeername()[0]
    except (OSError, AttributeError, IndexError):
        pass
    if isinstance(sock, ssl.SSLSocket):
        name, _proto, bits = sock.cipher() or (None, None, None)
        record["tls"] = {"version": sock.version(), "cipher": name, "cipher_bits": bits}
        cert = sock.getpeercert() or {}  # empty when the certificate is not verified
        if cert:
            record["certificate"] = {
                "subject": {k: v for rdn in cert.get("subject") or () for k, v in rdn},
                "issuer": {k: v for rdn in cert.get("issuer") or () for k, v in rdn},
                "not_before": _cert_time(cert.get("notBefore")), "not_after": _cert_time(cert.get("notAfter")),
                "serial_number": cert.get("serialNumber"),
                "subject_alt_names": [v for _k, v in cert.get("subjectAltName") or ()]}
    return {k: v for k, v in record.items() if v not in (None, "", [], {})}


def _cert_time(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(value), tz=timezone.utc).isoformat()
    except ValueError:
        return value


def _recipients(raw: Optional[str]) -> List[str]:
    out = [a.strip() for a in (raw or "").split(",") if a.strip()]
    if not out:
        raise RuntimeError(f"{LABEL}: no recipient address given")
    for a in out:
        if "@" not in a or any(c in a for c in "\r\n<> "):
            raise RuntimeError(f"{LABEL}: invalid recipient address {a!r}")
    return out


def _ics_text(value: str) -> str:
    """RFC 5545 §3.3.11 TEXT escaping."""
    return (value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def _fold(line: str) -> str:
    """RFC 5545 §3.1: fold content lines longer than 75 octets."""
    data, out = line.encode("utf-8"), []
    while len(data) > 75:
        cut = 75 if not out else 74
        while cut > 0 and (data[cut] & 0xC0) == 0x80:  # never split a UTF-8 sequence
            cut -= 1
        out.append(data[:cut].decode("utf-8"))
        data = data[cut:]
    out.append(data.decode("utf-8"))
    return "\r\n ".join(out)


def _ics_dt(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def build_invite(*, uid: str, organizer: str, attendees: List[str], subject: str,
                 description: str, start: datetime, minutes: int) -> str:
    lines = [
        "BEGIN:VCALENDAR", "PRODID:-//CAIVA//Committee Scheduler//EN", "VERSION:2.0",
        "CALSCALE:GREGORIAN", "METHOD:REQUEST", "BEGIN:VEVENT",
        f"UID:{uid}", f"DTSTAMP:{_ics_dt(datetime.now(timezone.utc))}",
        f"DTSTART:{_ics_dt(start)}", f"DTEND:{_ics_dt(start + timedelta(minutes=minutes))}",
        f"SUMMARY:{_ics_text(subject)}", f"DESCRIPTION:{_ics_text(description)}",
        f"ORGANIZER:mailto:{organizer}",
        *[f"ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{a}" for a in attendees],
        "SEQUENCE:0", "STATUS:CONFIRMED", "END:VEVENT", "END:VCALENDAR",
    ]
    return "\r\n".join(_fold(l) for l in lines) + "\r\n"


META = ProviderMeta(
    provider="smtp_email",
    label="Email (SMTP)",
    category="collab",
    description="Send alert emails and calendar invites (iCalendar) through any SMTP relay, such as Exchange, Postfix, SES or SendGrid.",
    auth_method="basic",
    fields=[
        ProviderField(key="smtp_host", label="SMTP host", kind="text", required=True,
                      placeholder="smtp.example.com", is_credential=False),
        ProviderField(key="smtp_port", label="SMTP port", kind="text", required=False,
                      placeholder="587", is_credential=False,
                      help_text="Default 587 (STARTTLS) or 465 (SSL)."),
        ProviderField(key="security", label="Connection security", kind="text", required=False,
                      placeholder="starttls", is_credential=False,
                      help_text="starttls (default), ssl (implicit TLS) or none (internal relay only)."),
        ProviderField(key="username", label="Username", kind="text", required=False,
                      help_text="Leave blank for an unauthenticated internal relay."),
        ProviderField(key="password", label="Password", kind="password", required=False),
        ProviderField(key="from_address", label="From address", kind="text", required=True,
                      placeholder="caiva-alerts@example.com", is_credential=False),
        ProviderField(key="default_recipients", label="Default recipients", kind="text", required=False,
                      is_credential=False, help_text="Comma-separated addresses used when an alert names no recipient."),
    ],
    adapter_cls=SmtpEmailAdapter,
    docs_url="https://datatracker.ietf.org/doc/html/rfc6047",
)
