"""Mattermost adapter: post alerts to channels via the Mattermost API v4.

Works with self-hosted and cloud Mattermost. Auth is
`Authorization: Bearer <token>`, using a personal access token or a bot account
token that is a member of the target channels.

  * test_connection: GET  /api/v4/users/me
  * send_message:    POST /api/v4/posts  {channel_id, message}
  * fetch_devices:   the server itself onto the inventory (self-hosted only; read-only):
      GET /api/v4/system/ping?get_server_status=true&use_rest_semantics=true  (no permission;
          root_status needs manage_system)
      GET /api/v4/config/client?format=old    (build + security settings, no permission)
      GET /api/v4/license/client?format=old   (licence, no permission)
      GET /api/v4/cluster/status              (one asset per HA node; manage_system, else skipped)
      GET /api/v4/analytics/old?name=standard|extra_counts  (server counts; get_analytics, else a note)
      GET /api/v4/system/support_packet?basic_server_logs=false  (a ZIP; a system-console read permission
          and an E10/E20 licence, else a note): each node's diagnostics.yaml (OS, kernel, memory, database
          type/version, file store, LDAP / SAML / TLS certificate status, config flags). Read in memory; the
          other files (logs, sanitized config, stats, jobs, plugins) are not read.
  * reports (sync history): GET /api/v4/audits?page&per_page (read_audits, else a note)

Mattermost has no meeting-scheduling or recording REST API (Calls is a plugin
without one), so schedule_meeting raises a clear error and
list_recent_recordings returns [].

API reference: https://developers.mattermost.com/api-documentation/
"""
from __future__ import annotations

import io
import json
import posixpath
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional

import yaml
from urllib.parse import urlparse

from ..base import CollabAdapter, CollabMessage, ConnectionTestResult, EndpointDevice, MeetingRequest
from ..registry import ProviderField, ProviderMeta
from ._collab_reads import optional, pages
from ._saas_http import base_url, check, http, probe

LABEL = "Mattermost"
_CLOUD = (".cloud.mattermost.com",)  # Mattermost Cloud workspaces are Mattermost's hosts, not the bank's
_LICENCE_PERSONAL = ("Name", "Email")  # the licence's customer contact (GetClientLicense)
_CONFIG_SECRETS = ("GoogleDeveloperKey", "GiphySdkKey", "AsymmetricSigningPublicKey")  # API keys handed to clients
_AUDIT_PAGE = 200
_PACKET_MAX = 50 * 1024 * 1024    # an older server ignores basic_server_logs=false and zips its logs too
_DIAGNOSTICS_MAX = 1024 * 1024     # diagnostics.yaml is a few KB; a bigger member is not unpacked


class MattermostAdapter(CollabAdapter):
    provider = "mattermost"

    def _request(self, method: str, path: str, **kwargs):
        token = self.credentials.get("access_token")
        if not token:
            raise RuntimeError(f"{LABEL}: access token is missing")
        url = f"{base_url(self.console_url, LABEL)}/api/v4{path}"
        return http(method, url, label=LABEL, verify=self.verify_ssl,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, **kwargs)

    def test_connection(self) -> ConnectionTestResult:
        def run():
            resp = check(self._request("GET", "/users/me"), LABEL, "users/me")
            me = resp.json()
            return resp.headers.get("X-Version-Id"), {"user_id": me.get("id"), "username": me.get("username")}
        return probe(LABEL, run, "Authenticated to Mattermost.")

    def send_message(self, channel_id: str, message: CollabMessage) -> str:
        channel = channel_id or self.config.get("default_channel_id")
        if not channel:
            raise RuntimeError(f"{LABEL}: no channel given and no default channel configured")
        text = f"#### {message.title}\n{message.body_markdown}"
        if message.link_url:
            text += f"\n[View in CAIVA]({message.link_url})"
        resp = self._request("POST", "/posts", json={"channel_id": channel, "message": text})
        return str(check(resp, LABEL, "create post").json().get("id") or "")

    def schedule_meeting(self, request: MeetingRequest) -> Dict[str, Any]:
        raise RuntimeError("Mattermost has no meeting-scheduling API; schedule meetings through Teams, Zoom, Webex or Email.")

    def list_recent_recordings(self, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
        return []  # no recordings API

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """The self-hosted Mattermost server: one asset per cluster node (cluster/status, admin token),
        else one for the server URL. Each carries the server health, build and security settings."""
        host = (urlparse(base_url(self.console_url, LABEL)).hostname or "").lower()
        if not host or host.endswith(_CLOUD):
            return []
        get = lambda path, what, **kw: check(self._request("GET", path, **kw), LABEL, what).json()  # noqa: E731
        self.read_notes: Dict[str, str] = {}
        shared = {
            "server": get("/system/ping", "system ping",
                          params={"get_server_status": "true", "use_rest_semantics": "true"}),
            "config": {k: v for k, v in (get("/config/client", "client config", params={"format": "old"})
                                         or {}).items() if k not in _CONFIG_SECRETS},
            "license": {k: v for k, v in (get("/license/client", "client license", params={"format": "old"})
                                          or {}).items() if k not in _LICENCE_PERSONAL},
        }
        counts: Dict[str, Any] = {}
        for name in ("standard", "extra_counts"):  # rows of {name, value}
            rows = optional(self.read_notes, f"analytics {name}",
                            lambda n=name: get("/analytics/old", f"analytics {n}", params={"name": n}), [])
            counts.update({r["name"]: r.get("value") for r in rows or [] if isinstance(r, dict) and r.get("name")})
        if counts:
            shared["analytics"] = counts
        packet = optional(self.read_notes, "support packet", self._support_packet) or {}
        audits = optional(self.read_notes, "audits", self._audits)
        self.reports = {"audits": audits} if audits is not None else {}
        try:
            nodes = [n for n in get("/cluster/status", "cluster status") or [] if isinstance(n, dict)]
        except RuntimeError:  # manage_system missing (a plain bot token): the server URL stands for the server
            nodes = []
        if not nodes:
            return [_server(host, None, shared, packet)]
        return [_server(host, n, shared, packet) for n in nodes]

    def _support_packet(self) -> Dict[str, Dict[str, Any]]:
        """{node folder ("" standalone, the node's host name in a cluster): its diagnostics.yaml}."""
        resp = check(self._request("GET", "/system/support_packet", params={"basic_server_logs": "false"},
                                   stream=True), LABEL, "support packet")
        try:
            body = resp.raw.read(_PACKET_MAX + 1, decode_content=True)
        finally:
            resp.close()
        if len(body) > _PACKET_MAX:
            raise RuntimeError(f"packet larger than {_PACKET_MAX // (1024 * 1024)} MB")
        out: Dict[str, Dict[str, Any]] = {}
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            for info in zf.infolist():
                if posixpath.basename(info.filename) != "diagnostics.yaml" or info.file_size > _DIAGNOSTICS_MAX:
                    continue
                diag = yaml.safe_load(zf.read(info))
                if isinstance(diag, dict):  # YAML timestamps -> ISO strings, so the record stores as JSON
                    out[posixpath.dirname(info.filename)] = json.loads(json.dumps(diag, default=str))
        if not out:
            raise RuntimeError("no diagnostics.yaml in the packet (server older than 9.11)")
        return out


    def _audits(self) -> List[Dict[str, Any]]:
        """Every page of the server audit log; the session id is a credential and is not kept."""
        def page(cursor):
            n = cursor or 0
            rows = check(self._request("GET", "/audits", params={"page": n, "per_page": _AUDIT_PAGE}),
                         LABEL, "audits").json() or []
            return [{k: v for k, v in r.items() if k != "session_id"} for r in rows if isinstance(r, dict)], \
                (n + 1 if len(rows) >= _AUDIT_PAGE else None)
        return pages(page)


def _server(host: str, node: Optional[Dict[str, Any]], shared: Dict[str, Any],
            packet: Dict[str, Dict[str, Any]]) -> EndpointDevice:
    name = (node or {}).get("hostname") or host
    diag = packet.get(name) or packet.get("") or (next(iter(packet.values())) if len(packet) == 1 else None)
    raw = {**({"node": node} if node else {}), **shared, **({"support_packet": diag} if diag else {})}
    status = str(shared["server"].get("status") or "").lower() or None
    srv = (diag or {}).get("server") or {}
    os_name = ((srv.get("os_release") or {}).get("pretty_name")
               or " ".join(str(x) for x in (srv.get("os"), srv.get("kernel_release")) if x) or None)
    return EndpointDevice(device_id=str((node or {}).get("id") or host), host_name=name,
                          ip_address=(node or {}).get("ipaddress") or None, os_name=os_name,
                          agent_status=status, raw=raw)


META = ProviderMeta(
    provider="mattermost",
    label="Mattermost",
    category="collab",
    description="Post alerts and findings to Mattermost channels (self-hosted or cloud) with a bot or personal access token.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Server URL", kind="url", required=True,
                      placeholder="https://mattermost.example.com", is_credential=False),
        ProviderField(key="access_token", label="Bot / personal access token", kind="password", required=True,
                      help_text="A self-hosted server also lands on the inventory; a system-admin token adds each cluster node and the run-as-root check."),
        ProviderField(key="default_channel_id", label="Default channel id", kind="text", required=False,
                      is_credential=False, help_text="Channel used when an alert does not name one."),
    ],
    adapter_cls=MattermostAdapter,
    docs_url="https://developers.mattermost.com/api-documentation/#/operations/CreatePost",
)
