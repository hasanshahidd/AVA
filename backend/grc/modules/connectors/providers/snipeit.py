"""Snipe-IT adapter — configuration-item import.

Reads hardware assets via `GET /api/v1/hardware?offset=&limit=` with a Bearer
personal access token → `{"total": N, "rows": [...]}`. Model, manufacturer,
category, status label and location arrive as `{"id", "name"}` objects; MAC /
IP come from custom fields (any field whose name contains "MAC" / "IP").
Pull-only.

API reference: https://snipe-it.readme.io/reference/hardware-list
"""
from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from ._saas_http import base_url, check, http, probe

LABEL = "Snipe-IT"
_PAGE = 500


class SnipeItAdapter(CmdbAdapter):
    provider = "snipeit"

    def _page(self, offset: int, size: int) -> Dict[str, Any]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError(f"{LABEL}: API token is missing")
        resp = http("GET", f"{base_url(self.console_url, LABEL)}/api/v1/hardware", label=LABEL,
                    verify=self.verify_ssl, params={"offset": offset, "limit": size},
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        body = check(resp, LABEL, "hardware read").json() or {}
        # Snipe-IT reports some failures as 200 + {"status": "error"}.
        if body.get("status") == "error":
            raise RuntimeError(f"{LABEL}: {str(body.get('messages'))[:200]}")
        return body

    def test_connection(self) -> ConnectionTestResult:
        def run():
            return {"total_records": self._page(0, 1).get("total")}
        return probe(LABEL, run, "Connected to Snipe-IT: read access to hardware.")

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read is cheap at this cap and the upsert is idempotent.
        cis: List[ConfigurationItem] = []
        offset = 0
        while len(cis) < limit:
            body = self._page(offset, _PAGE)
            rows = body.get("rows") or []
            cis.extend(_to_ci(r) for r in rows)
            offset += len(rows)
            total = body.get("total")
            if not rows or (total is not None and offset >= int(total)):
                break
        return cis[:limit]


def _name(v: Any) -> Optional[str]:
    v = v.get("name") if isinstance(v, dict) else v
    # Snipe-IT HTML-escapes strings in API output (e.g. "AT&amp;T").
    return (html.unescape(str(v)).strip() or None) if v not in (None, "") else None


def _custom(r: Dict[str, Any], needle: str) -> Optional[str]:
    for label, f in (r.get("custom_fields") or {}).items():
        if needle in str(label).upper().split() and isinstance(f, dict) and f.get("value"):
            return str(f["value"]).strip()
    return None


def _to_ci(r: Dict[str, Any]) -> ConfigurationItem:
    name = _name(r.get("name")) or _name(r.get("asset_tag")) or _name(r.get("serial")) or ""
    return ConfigurationItem(
        source_id=str(r.get("id") or name), name=name, ci_type=_name(r.get("category")),
        host_name=_name(r.get("name")), ip_address=_custom(r, "IP"), mac_address=_custom(r, "MAC"),
        serial_number=_name(r.get("serial")), manufacturer=_name(r.get("manufacturer")),
        model=_name(r.get("model")), location=_name(r.get("location")) or _name(r.get("rtd_location")),
        status=_name(r.get("status_label")), raw=r,
        # checked out to a location / asset: kept; to a user: a person, never put on the asset (owner rule)
        owner=_name(r["assigned_to"]) if isinstance(r.get("assigned_to"), dict)
        and r["assigned_to"].get("type") in ("location", "asset") else None,
    )


META = ProviderMeta(
    provider="snipeit",
    label="Snipe-IT",
    category="cmdb",
    description="Import hardware assets from Snipe-IT with serial, model, manufacturer, location and status (plus MAC/IP custom fields).",
    auth_method="token",
    fields=[
        ProviderField(key="console_url", label="Snipe-IT URL", kind="url",
                      placeholder="https://snipeit.example.com", is_credential=False),
        ProviderField(key="api_token", label="API token", kind="password", required=True,
                      help_text="Personal access token of a user with view permission on assets."),
    ],
    adapter_cls=SnipeItAdapter,
    docs_url="https://snipe-it.readme.io/reference/hardware-list",
)
