"""One page per connected connector on an asset, built from that connector's field template.

A connector's page exists only while the connector is connected (connection active and its
status "connected"): the section it wrote on the asset (platform_properties.connector_<provider>)
stays in the database, but a disconnected, failed or deleted connection hides the page and
its Risk Posture fields. Every template field is listed, reported or not, grouped and sorted
A-Z, so a page is complete the moment the connector reports the asset.
"""
from __future__ import annotations

from typing import Any, Dict, List

from .connector_asset import PREFIX, score_value

# (group title, words in the field key that put a field there), first match wins
_GROUPS = [
    ("Operating system", ("os_", "os", "kernel", "platform", "build", "architecture", "patch")),
    ("Agent and sensor", ("agent", "sensor", "version", "policy", "policies", "onboard", "provision", "update", "collector", "heartbeat", "health", "status", "isolation", "containment", "rfm")),
    ("Hardware", ("serial", "model", "manufacturer", "vendor", "chassis", "cpu", "memory", "ram", "disk", "storage", "hardware", "type", "product", "encrypt")),
    ("Network", ("ip", "mac", "domain", "fqdn", "dns", "port", "service", "network", "asn", "isp", "country", "location", "url", "cert", "tls")),
    ("Organisation", ("group", "site", "ou", "owner", "department", "tag", "label", "managed", "environment", "location", "cost", "business", "lifecycle", "assigned")),
    ("Timeline", ("seen", "date", "created", "updated", "sync", "last_", "first_", "expir", "age")),
]
RISK_GROUP = "Risk and protection"
OTHER_GROUP = "Other details"
GROUP_ORDER = [RISK_GROUP] + [g for g, _ in _GROUPS] + [OTHER_GROUP]


def field_group(f: Any) -> str:
    if getattr(f, "score", None):
        return RISK_GROUP
    key = (getattr(f, "key", "") or "").lower()
    parts = set(key.split("_"))
    for title, words in _GROUPS:
        if any(w in parts or (w.endswith("_") and key.startswith(w)) or (len(w) > 3 and w in key) for w in words):
            return title
    return OTHER_GROUP


def connected_connections(db, tenant_id: int) -> Dict[str, Any]:
    """provider -> its connected connection (newest sync first wins)."""
    from grc.models import IntegrationConnection
    rows = (db.query(IntegrationConnection)
            .filter(IntegrationConnection.tenant_id == tenant_id,
                    IntegrationConnection.is_active.is_(True),
                    IntegrationConnection.status == "connected")
            .order_by(IntegrationConnection.last_sync_at.desc().nullslast()).all())
    out: Dict[str, Any] = {}
    for c in rows:
        out.setdefault(c.integration_type, c)
    return out


def _field_row(f: Any, data: Dict[str, Any]) -> Dict[str, Any]:
    value = data.get(f.key)
    risk = score_value(f, value) if f.score else None
    return {"key": f.key, "label": f.label, "type": f.type, "value": value, "reported": value not in (None, "", [], {}),
            "facet": bool(f.facet), "scored": bool(f.score), "weight": float(f.weight) if f.score else None,
            "risk": None if risk is None else round(float(risk), 4)}


def build_page(meta: Any, section: Dict[str, Any], conn: Any) -> Dict[str, Any]:
    data = section.get("data") or {}
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for f in meta.asset_fields:
        groups.setdefault(field_group(f), []).append(_field_row(f, data))
    known = {f.key for f in meta.asset_fields}
    extra = [{"key": k, "label": k.replace("_", " ").capitalize(), "type": "text", "value": v, "reported": True,
              "facet": False, "scored": False, "weight": None, "risk": None, "template": False}
             for k, v in data.items() if k not in known and v not in (None, "", [], {})]
    if extra:
        groups.setdefault(OTHER_GROUP, []).extend(extra)
    scored = [r for rows in groups.values() for r in rows if r["scored"]]
    return {
        "provider": meta.provider, "label": meta.label, "category": meta.category,
        "connection": {"id": conn.id, "name": conn.connection_name, "status": conn.status,
                       "last_sync_at": conn.last_sync_at.isoformat() if conn.last_sync_at else None},
        "record_id": section.get("record_id"), "last_seen": section.get("last_seen"), "synced_at": section.get("synced_at"),
        "agent_status": section.get("agent_status"), "isolated": section.get("isolated"),
        "fields_total": sum(len(r) for r in groups.values()),
        "fields_reported": sum(1 for rows in groups.values() for r in rows if r["reported"]),
        "risk": {"scored": len(scored), "measured": sum(1 for r in scored if r["risk"] is not None),
                 "at_risk": sum(1 for r in scored if (r["risk"] or 0) > 0)},
        "groups": [{"title": g, "fields": sorted(groups[g], key=lambda r: r["label"].lower())}
                   for g in GROUP_ORDER if groups.get(g)],
        # every value the vendor sent for this asset, A-Z (personal keys were dropped when stored)
        "all_fields": [{"path": k, "value": v} for k, v in sorted((section.get("all_fields") or {}).items(),
                                                                key=lambda kv: kv[0].lower())],
        "alerts": [],
    }


def asset_pages(db, asset) -> Dict[str, Any]:
    """{pages: one per connected connector that reports this asset, not_reporting: connected
    device connectors that have a template but do not report it (a coverage gap)}."""
    from grc.modules.connectors.registry import PROVIDER_REGISTRY
    conns = connected_connections(db, asset.tenant_id)
    pp = asset.platform_properties if isinstance(asset.platform_properties, dict) else {}
    pages, gaps = [], []
    for provider, conn in conns.items():
        meta = PROVIDER_REGISTRY.get(provider)
        if meta is None or not meta.asset_fields:
            continue
        sec = pp.get(PREFIX + provider)
        if isinstance(sec, dict):
            pages.append(build_page(meta, sec, conn))
        elif meta.category in ("edr", "cmdb"):
            gaps.append({"provider": provider, "label": meta.label, "category": meta.category})
    _attach_alerts(db, asset, pages)
    # the connector tab header: "Auto-sync every 15 min · next 11:30 · last 11:15"
    from grc.modules.connectors import auto_sync
    autos = auto_sync.views(db, asset.tenant_id, list(conns.values())) if pages else {}
    for p in pages:
        p["connection"]["auto_sync"] = autos.get(p["connection"]["id"])
    pages.sort(key=lambda p: (p["category"] != "edr", p["label"].lower()))
    return {"pages": pages, "not_reporting": sorted(gaps, key=lambda g: g["label"].lower())}


_MAX_ALERTS = 200


def _attach_alerts(db, asset, pages: List[Dict[str, Any]]) -> None:
    """The alerts / detections / events each connector reported for this asset (from its sync runs)."""
    if not pages:
        return
    try:
        from grc.modules.risk_posture.telemetry import load_index
        recs = load_index(db, asset.tenant_id)["by_asset"].get(asset.id) or []
    except Exception:  # noqa: BLE001 - the page still shows its fields when alerts cannot be read
        import logging
        logging.getLogger(__name__).warning("connector page alerts failed", exc_info=True)
        return
    by_provider: Dict[str, List[Dict[str, Any]]] = {}
    for r in recs:
        by_provider.setdefault(r.get("provider"), []).append({
            "id": r.get("id"), "kind": r.get("kind"), "title": r.get("title"), "severity": r.get("severity"),
            "observed_at": r["observed_at"].isoformat() if hasattr(r.get("observed_at"), "isoformat") else r.get("observed_at"),
            "cves": r.get("cves") or []})
    for p in pages:
        rows = sorted(by_provider.get(p["provider"], []), key=lambda x: str(x.get("observed_at") or ""), reverse=True)
        p["alerts"] = rows[:_MAX_ALERTS]
        p["alerts_total"] = len(rows)
