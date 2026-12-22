"""OWASP API Security Top 10 (2023) summary: open API findings counted per category, per API and for the
whole catalogue, worst APIs first. The category is the one every API-lane finding states at the start of
its description ("OWASP API Security Top 10: APIn:2023 ...", api_scan_tools._row)."""
from __future__ import annotations

import re

from sqlalchemy import or_
from sqlalchemy.orm import Session

from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink

TOP10 = {
    "API1": "Broken Object Level Authorization", "API2": "Broken Authentication",
    "API3": "Broken Object Property Level Authorization", "API4": "Unrestricted Resource Consumption",
    "API5": "Broken Function Level Authorization", "API6": "Unrestricted Access to Sensitive Business Flows",
    "API7": "Server Side Request Forgery", "API8": "Security Misconfiguration",
    "API9": "Improper Inventory Management", "API10": "Unsafe Consumption of APIs",
}
_SEV_RANK = ("critical", "high", "medium", "low", "info")
def still_open():
    """The one "open" rule: what the Vulnerability Register does not list as closed (its own list)."""
    from grc.modules.vuln_management.routers.vulnerabilities import _LIST_CLOSED_STATUSES  # lazy: no import cycle
    return Vulnerability.status.notin_(_LIST_CLOSED_STATUSES)
_CAT = re.compile(r"OWASP API Security Top 10: (API\d{1,2}):2023")


def category_of(description: str | None) -> str | None:
    m = _CAT.search(description or "")
    return m.group(1) if m and m.group(1) in TOP10 else None


def owasp_summary(db: Session, tid: int, asset_id: int | None = None) -> dict:
    q = db.query(ITAsset.id, ITAsset.name).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api")
    if asset_id is not None:
        q = q.filter(ITAsset.id == asset_id)
    names = dict(q.all())
    per = {aid: {"id": aid, "name": n, "categories": dict.fromkeys(TOP10, 0),
                 "severities": dict.fromkeys(_SEV_RANK, 0), "total": 0} for aid, n in names.items()}
    if names:
        rows = (db.query(VulnerabilityAssetLink.asset_id, Vulnerability.severity, Vulnerability.description)
                .join(Vulnerability, Vulnerability.id == VulnerabilityAssetLink.vulnerability_id)
                .filter(Vulnerability.tenant_id == tid, VulnerabilityAssetLink.asset_id.in_(list(names)),
                        still_open(),
                        or_(Vulnerability.plugin_family == "API Security",
                            Vulnerability.source.like("%api-%"))).all())
        for aid, sev, desc in rows:
            cat = category_of(desc)
            if cat is None:
                continue
            a = per[aid]
            a["categories"][cat] += 1
            a["total"] += 1
            s = (sev or "info").lower()
            a["severities"][s if s in a["severities"] else "info"] += 1
    apis = sorted(per.values(), key=lambda a: tuple(-a["severities"][s] for s in _SEV_RANK) + (a["name"] or "",))
    catalogue = {c: sum(a["categories"][c] for a in apis) for c in TOP10}
    return {"categories": TOP10, "catalogue": catalogue, "total": sum(catalogue.values()), "apis": apis}
