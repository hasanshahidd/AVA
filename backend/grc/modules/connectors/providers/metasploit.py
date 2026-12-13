"""Metasploit RPC (msfrpcd) adapter — pen-test inbound.

Talks to `msfrpcd` over its HTTPS RPC interface. Pulls successful
`session` rows + their loot to confirm "this CVE was exploited
on this host" — boosts vuln priority and links into the pen-test
findings register.

Auth: token-based. `auth.login(user, pass)` issues a temporary token
(msfrpcd expires it after ~5 minutes idle); every other call passes it as the
first argument. A 401 (expired / invalid token) triggers one re-login. Errors
come back as a MessagePack map {error, error_class, error_message} with the
HTTP status msfrpcd chose (401 auth, 500 otherwise).

CVEs come from each exploit module's own references (`module.info` →
references [["CVE", "2017-0143"], ...]), falling back to a cve_YYYY_NNNN
module name. Each session also keeps that module's info (name, rank, disclosure date, description,
references) and the target's host record from the Metasploit database (`db.hosts` addresses=<ip>: OS,
MAC, name, purpose). Loot and credentials are not read: they hold captured secrets.

Encoding: MessagePack via `ormsgpack` (a pinned backend dependency). Ruby
msgpack sends binary-encoded strings and integer session ids as map keys, so
replies are decoded with OPT_NON_STR_KEYS and bytes turned back into text.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import ormsgpack

from .. import guarded_http as requests

from ..base import ConnectionTestResult, ExploitConfirmation, PenTestAdapter
from ..registry import ProviderField, ProviderMeta
from ._adapter_kit import finding_of, note_read

logger = logging.getLogger(__name__)


class _Unauthorized(RuntimeError):
    pass


def _text(v: Any) -> Any:
    """msgpack bin -> str, recursively (keys and values)."""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, dict):
        return {_text(k): _text(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_text(x) for x in v]
    return v


class MetasploitAdapter(PenTestAdapter):
    provider = "metasploit"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cve_cache: Dict[str, List[str]] = {}
        self._module_info: Dict[str, Dict[str, Any]] = {}
        self._hosts: Dict[str, Any] = {}

    # ─── Helpers ────────────────────────────────────────────────────

    def _rpc(self, method: str, *args: Any) -> Any:
        if method == "auth.login":
            return self._send([method, *args])
        token = self.oauth_tokens.get("msfrpc_token") or self._login()
        try:
            return self._send([method, token, *args])
        except _Unauthorized:
            return self._send([method, self._login(), *args])  # temporary token expired

    def _send(self, payload: List[Any]) -> Any:
        resp = requests.post(
            f"{self.console_url}/api/",
            data=ormsgpack.packb(payload),
            headers={"Content-Type": "binary/message-pack"},
            verify=self.verify_ssl,
            timeout=30,
        )
        try:
            body = _text(ormsgpack.unpackb(resp.content, option=ormsgpack.OPT_NON_STR_KEYS)) if resp.content else None
        except ormsgpack.MsgpackDecodeError:
            body = None
        if resp.status_code == 401:
            raise _Unauthorized("msfrpcd rejected the credentials or token (401)")
        err = body.get("error_message") if isinstance(body, dict) and body.get("error") else None
        if resp.status_code != 200 or err:
            raise RuntimeError(f"msfrpcd {payload[0]} failed ({resp.status_code}): {str(err or '')[:200]}".rstrip(": "))
        return body

    def _login(self) -> str:
        user = self.credentials.get("username") or "msf"
        pwd = self.credentials.get("password")
        if not pwd:
            raise RuntimeError("Metasploit credentials missing password")
        try:
            reply = self._rpc("auth.login", user, pwd)
        except _Unauthorized:
            raise RuntimeError("msfrpcd login failed (401) — check the RPC username and password") from None
        token = reply.get("token") if isinstance(reply, dict) and reply.get("result") == "success" else None
        if not token:
            raise RuntimeError("msfrpcd auth.login returned no token")
        # Cache for next call within the adapter lifetime.
        self.oauth_tokens["msfrpc_token"] = token
        return token

    def _module_cves(self, module: str) -> List[str]:
        """CVE references of an exploit module, e.g. exploit/windows/smb/ms17_010_eternalblue."""
        if module in self._cve_cache:
            return self._cve_cache[module]
        kind, _, name = module.partition("/")
        cves: List[str] = []
        if kind and name:
            try:
                info = self._rpc("module.info", kind, name)
                if isinstance(info, dict):
                    self._module_info[module] = {k: info.get(k) for k in (
                        "type", "name", "fullname", "rank", "disclosuredate", "description", "references",
                        "platform", "arch", "check", "privileged", "license", "notes") if info.get(k) not in (None, "")}
                for ref in (info or {}).get("references") or []:
                    if isinstance(ref, (list, tuple)) and len(ref) == 2 and str(ref[0]).upper() == "CVE":
                        cves.append(f"CVE-{ref[1]}")
            except RuntimeError as exc:  # module renamed / removed since the session opened
                logger.info("msfrpcd module.info %s failed: %s", module, exc)
        self._cve_cache[module] = cves or _cves_from_exploit_name(module)
        return self._cve_cache[module]

    # ─── BaseConnectorAdapter ───────────────────────────────────────

    def test_connection(self) -> ConnectionTestResult:
        try:
            reply = self._rpc("core.version")
            version = reply.get("version") if isinstance(reply, dict) else None
            return ConnectionTestResult(
                success=True,
                message="Authenticated to msfrpcd.",
                server_version=version or "unknown",
                details=reply if isinstance(reply, dict) else {},
            )
        except Exception as exc:
            logger.exception("Metasploit test_connection failed")
            return ConnectionTestResult(success=False, message=str(exc))

    # ─── PenTestAdapter ─────────────────────────────────────────────

    def fetch_exploits(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> List[ExploitConfirmation]:
        # last_sync_at is naive UTC; comparing it to the aware session times raised
        # TypeError, failing every sync after the first one.
        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        sessions_reply = self._rpc("session.list")
        if not isinstance(sessions_reply, dict):
            return []

        confirmations: List[ExploitConfirmation] = []
        for sess_id, info in sessions_reply.items():
            if not isinstance(info, dict):
                continue
            opened = info.get("opened") or info.get("session_host_open_time") or time.time()
            try:
                ts = datetime.fromtimestamp(float(opened), tz=timezone.utc)
            except Exception:
                ts = datetime.now(timezone.utc)
            if since and ts < since:
                continue

            exploit = info.get("via_exploit") or info.get("exploit") or ""
            host = info.get("session_host") or info.get("target_host")
            peer = str(info.get("tunnel_peer") or "")  # "10.0.0.5:49160" -> the target address
            ip = peer.rsplit(":", 1)[0] if ":" in peer else (peer or info.get("ip"))
            cve_ids = self._module_cves(exploit) if exploit else []
            raw = dict(info)
            if self._module_info.get(exploit):
                raw["module"] = self._module_info[exploit]
            host_rec = self._host(ip) if ip else None
            if host_rec:
                raw["host"] = host_rec

            confirmations.append(ExploitConfirmation(
                source_id=str(sess_id),
                timestamp=ts,
                cve_ids=cve_ids,
                target_host=host,
                target_ip=ip,
                exploit_name=exploit,
                payload=info.get("via_payload"),
                raw=raw,
                finding=_finding(raw, exploit, ip),
            ))
            if len(confirmations) >= limit:
                break
        return confirmations


    def _host(self, ip: str) -> Optional[Dict[str, Any]]:
        """The target's row in the Metasploit database (db.hosts), once per address; noted if no database."""
        if ip in self._hosts:
            return self._hosts[ip]
        rec = None
        if not getattr(self, "_no_db", False):
            try:
                reply = self._rpc("db.hosts", {"addresses": ip, "limit": 1})
                rows = (reply or {}).get("hosts") if isinstance(reply, dict) else None
                rec = next((h for h in rows or [] if isinstance(h, dict)), None)
            except RuntimeError as exc:  # no database connected to msfrpcd
                self._no_db = True
                note_read(self, "db.hosts", f"not read: {str(exc)[:200]}")
        self._hosts[ip] = rec
        return rec


def _finding(raw: Dict[str, Any], exploit: str, ip: Optional[str]) -> Dict[str, Any]:
    """A session + its module info -> the register's columns."""
    mod = raw.get("module") or {}
    refs = [f"{r[0]}-{r[1]}" for r in mod.get("references") or [] if isinstance(r, (list, tuple)) and len(r) == 2]
    return finding_of(title=mod.get("name") or exploit, description=str(mod.get("description") or "")[:4000] or None,
                      recommendation=("References: " + ", ".join(refs))[:4000] if refs else None,
                      evidence=f"{raw.get('type') or 'session'} session via {exploit}"
                               f"{' with ' + str(raw['via_payload']) if raw.get('via_payload') else ''}"
                               f"{' to ' + str(raw.get('tunnel_peer') or ip) if (raw.get('tunnel_peer') or ip) else ''}")


def _cves_from_exploit_name(name: str) -> List[str]:
    """Best-effort CVE extraction from a Metasploit module path like
    `exploit/windows/smb/ms17_010_eternalblue` → `[CVE-2017-0143, …]`.

    We can't do this purely from the path; we just look for explicit
    `cve_YYYY_NNNN` patterns embedded in module names some modules use.
    Adapter returns empty when nothing parses, and the consumer falls
    back to per-host matching.
    """
    import re
    matches = re.findall(r"cve[\-_](\d{4})[\-_](\d{4,7})", name or "", re.IGNORECASE)
    return [f"CVE-{y}-{n}" for y, n in matches]


META = ProviderMeta(
    provider="metasploit",
    label="Metasploit",
    category="pentest",
    description="Pull successful exploit sessions from msfrpcd. Confirmed exploits boost the linked vulnerabilities' composite priority.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="msfrpcd URL", kind="url",
                      placeholder="https://msfrpcd.example.com:55553",
                      is_credential=False),
        ProviderField(key="username", label="RPC username",
                      kind="text", required=False, placeholder="msf"),
        ProviderField(key="password", label="RPC password",
                      kind="password", required=True),
    ],
    adapter_cls=MetasploitAdapter,
    docs_url="https://docs.metasploit.com/api/Msf/RPC/RPC_Auth.html",
)
