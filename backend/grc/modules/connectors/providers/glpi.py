"""GLPI adapter — configuration-item import (GLPI REST API, apirest.php).

  * `GET <base>/initSession` with `Authorization: user_token <token>` (+ optional
    `App-Token`) → `{"session_token": ...}`.
  * `GET <base>/Computer?expand_dropdowns=true&with_networkports=true&range=<start>-<end>`
    with the `Session-Token` header → a JSON list of full Computer records (200 full /
    206 partial); the total is in the `Content-Range: <start>-<end>/<total>` header.
  * `GET <base>/killSession` releases the session (best-effort).

Dropdown ids (manufacturer, model, location, state, type) come back as names
thanks to `expand_dropdowns`. IP/MAC live on network ports, not on the
Computer item, so matching uses serial and name. Pull-only.

API reference: https://github.com/glpi-project/glpi/blob/main/apirest.md
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, probe

logger = logging.getLogger(__name__)

LABEL = "GLPI"
_PAGE = 100


class GlpiAdapter(CmdbAdapter):
    provider = "glpi"

    def _headers(self, session: Optional[str] = None) -> Dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.credentials.get("app_token"):
            h["App-Token"] = self.credentials["app_token"]
        if session:
            h["Session-Token"] = session
        return h

    def _get(self, path: str, session: Optional[str] = None, **kw):
        return http("GET", f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, headers={**self._headers(session), **kw.pop("headers", {})}, **kw)

    def _open(self) -> str:
        token = self.credentials.get("user_token")
        if not token:
            raise RuntimeError(f"{LABEL}: user API token is missing")
        resp = check(self._get("/initSession", headers={"Authorization": f"user_token {token}"}), LABEL, "login")
        session = (resp.json() or {}).get("session_token")
        if not session:
            raise RuntimeError(f"{LABEL}: initSession returned no session_token")
        return session

    def _close(self, session: str) -> None:
        try:
            self._get("/killSession", session)
        except Exception:  # noqa: BLE001 — best-effort release
            logger.debug("GLPI killSession failed", exc_info=True)

    def _page(self, session: str, start: int, size: int):
        # with_networkports: the computer's network ports (MAC / IP) ride along in `_networkports`.
        resp = check(self._get("/Computer", session, params={
            "expand_dropdowns": "true", "with_networkports": "true", "range": f"{start}-{start + size - 1}"}),
            LABEL, "Computer read", ok=(200, 206))
        total = None
        crange = resp.headers.get("Content-Range") or ""
        if "/" in crange:
            try:
                total = int(crange.rsplit("/", 1)[1])
            except ValueError:
                pass
        return resp.json() or [], total

    def test_connection(self) -> ConnectionTestResult:
        def run():
            session = self._open()
            try:
                return {"total_records": self._page(session, 0, 1)[1]}
            finally:
                self._close(session)
        return probe(LABEL, run, "Connected to GLPI: read access to computers.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read is cheap at this cap and the upsert is idempotent.
        session = self._open()
        cis: List[ConfigurationItem] = []
        try:
            start = 0
            while len(cis) < limit:
                rows, total = self._page(session, start, _PAGE)
                cis.extend(_to_ci(r) for r in rows)
                start += len(rows)
                # Never ask past the total: GLPI rejects it with ERROR_RANGE_EXCEED_TOTAL.
                if not rows or (total is not None and start >= total) or (total is None and len(rows) < _PAGE):
                    break
        finally:
            self._close(session)
        return cis[:limit]


def _to_ci(r: Dict[str, Any]) -> ConfigurationItem:
    g = lambda k: (str(r.get(k)).strip() or None) if r.get(k) not in (None, "", 0) else None  # noqa: E731
    name = g("name") or g("serial") or ""
    return ConfigurationItem(
        source_id=str(r.get("id") or name), name=name, ci_type=g("computertypes_id"),
        host_name=g("name"), fqdn=name if "." in name else None, serial_number=g("serial"),
        manufacturer=g("manufacturers_id"), model=g("computermodels_id"),
        location=g("locations_id"), status=g("states_id"), raw=r,
        owner=g("users_id_tech") or g("groups_id_tech"),  # technician / group in charge of the hardware
    )


META = ProviderMeta(
    provider="glpi",
    label="GLPI",
    category="cmdb",
    description="Import computers from GLPI (REST API) with serial, manufacturer, model, location and state into your asset inventory.",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="API URL", kind="url",
                      placeholder="https://glpi.example.com/apirest.php", is_credential=False,
                      help_text="Full GLPI REST endpoint, ending in /apirest.php."),
        ProviderField(key="user_token", label="User API token", kind="password", required=True,
                      help_text="Remote access key from the service user's GLPI preferences."),
        ProviderField(key="app_token", label="App token", kind="password", required=False,
                      help_text="API client app token, if your GLPI API client requires one."),
    ],
    adapter_cls=GlpiAdapter,
    docs_url="https://github.com/glpi-project/glpi/blob/main/apirest.md",
)
