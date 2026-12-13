"""Snipe-IT adapter — configuration-item import.

Reads hardware assets via `GET /api/v1/hardware?offset=&limit=` with a Bearer
personal access token → `{"total": N, "rows": [...]}`. Model, manufacturer,
category, status label and location arrive as `{"id", "name"}` objects; MAC /
IP come from custom fields (any field whose name contains "MAC" / "IP").
Also read (optional, noted when refused): the licence seats checked out to each
asset (`GET /api/v1/licenses`, then `/api/v1/licenses/{id}/seats` ->
assigned_asset); seats held by users are people and are skipped. Pull-only.

API reference: https://snipe-it.readme.io/reference/hardware-list
"""
from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import CmdbAdapter, ConfigurationItem, ConnectionTestResult
from ..registry import ProviderField, ProviderMeta
from . import _cmdb_kit as kit
from ._saas_http import base_url, check, http, probe

LABEL = "Snipe-IT"
_PAGE = 500


class SnipeItAdapter(CmdbAdapter):
    provider = "snipeit"

    def _page(self, offset: int, size: int, path: str = "/api/v1/hardware", what: str = "hardware") -> Dict[str, Any]:
        token = self.credentials.get("api_token")
        if not token:
            raise RuntimeError(f"{LABEL}: API token is missing")
        resp = http("GET", f"{base_url(self.console_url, LABEL)}{path}", label=LABEL,
                    verify=self.verify_ssl, params={"offset": offset, "limit": size},
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        body = check(resp, LABEL, f"{what} read").json() or {}
        # Snipe-IT reports some failures as 200 + {"status": "error"}.
        if body.get("status") == "error":
            raise RuntimeError(f"{LABEL}: {str(body.get('messages'))[:200]}")
        return body

    def test_connection(self) -> ConnectionTestResult:
        def run():
            return {"total_records": self._page(0, 1).get("total")}
        return probe(LABEL, run, "Connected to Snipe-IT: read access to hardware.")

    def _rows(self, path: str, what: str, limit: int) -> List[Dict[str, Any]]:
        # Stop at `total`: past it Snipe-IT resets the offset to 0 and would repeat the first page.
        out: List[Dict[str, Any]] = []
        while len(out) < limit:
            body = self._page(len(out), _PAGE, path, what)
            rows = [r for r in body.get("rows") or [] if isinstance(r, dict)]
            out.extend(rows)
            total = body.get("total")
            if not rows or (total is not None and len(out) >= int(total)):
                break
        return out[:limit]

    def fetch_cis(self, *, since: Optional[datetime] = None, limit: int = 5000) -> List[ConfigurationItem]:
        # `since` ignored: a full read keeps every CI current and the upsert is idempotent.
        kit.start(self)
        assets = self._rows("/api/v1/hardware", "hardware", limit)
        seats = kit.extra_read(self, "licence seats (licenses/{id}/seats)",
                               lambda: self._seats({str(a.get("id")) for a in assets}))
        return [_to_ci(a, seats) for a in assets]

    def _seats(self, known: set) -> Dict[str, List[Dict[str, Any]]]:
        """Asset id -> the licence seats checked out to that asset (GET /api/v1/licenses, then
        /licenses/{id}/seats: LicenseSeatsTransformer assigned_asset). A seat held by a user is a person: skipped.
        Kept per seat: the licence's name, manufacturer, category, expiry / termination, maintained, seat count;
        never product_key / license_name / license_email / notes."""
        rows: List[Dict[str, Any]] = []
        for lic in self._rows("/api/v1/licenses", "licence", kit.EXTRA_ROWS):
            if not lic.get("seats"):
                continue
            meta = {k: v for k, v in {
                "license_id": lic.get("id"), "name": _name(lic.get("name")),
                "manufacturer": _name(lic.get("manufacturer")), "category": _name(lic.get("category")),
                "expiration_date": (lic.get("expiration_date") or {}).get("date"),
                "termination_date": (lic.get("termination_date") or {}).get("date"),
                "maintained": lic.get("maintained"), "seats": lic.get("seats")}.items() if v not in (None, "")}
            for seat in self._rows(f"/api/v1/licenses/{lic.get('id')}/seats", "licence seat", kit.EXTRA_ROWS):
                if isinstance(seat.get("assigned_asset"), dict):
                    rows.append({"asset_id": seat["assigned_asset"].get("id"), **meta})
        if not rows:
            return {}
        return kit.group(rows, lambda r: r.get("asset_id"), known, self, "licence seats")


def _name(v: Any) -> Optional[str]:
    v = v.get("name") if isinstance(v, dict) else v
    # Snipe-IT HTML-escapes strings in API output (e.g. "AT&amp;T").
    return (html.unescape(str(v)).strip() or None) if v not in (None, "") else None


def _custom(r: Dict[str, Any], needle: str) -> Optional[str]:
    for label, f in (r.get("custom_fields") or {}).items():
        if needle in str(label).upper().split() and isinstance(f, dict) and f.get("value"):
            return str(f["value"]).strip()
    return None


def _to_ci(r: Dict[str, Any], seats: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> ConfigurationItem:
    if seats is not None:  # read: the licences on this asset (none = an empty list); not read = absent
        held = [{k: v for k, v in x.items() if k != "asset_id"} for x in seats.get(str(r.get("id")), [])]
        ends = sorted(str(x["expiration_date"]) for x in held if x.get("expiration_date"))
        r = {**r, "licenses": held, **({"license_first_expiry": ends[0]} if ends else {})}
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
