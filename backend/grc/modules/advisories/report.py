"""Downloadable advisory reports (PDF / Word / CSV).

The per-advisory report is built at request time from the live advisory, so it is
always current. Rendering reuses the artifact exporter (markdown -> reportlab /
python-docx), so there is no second renderer to maintain.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from ...models import Vulnerability
from ...routers._artifact_export import build_export
from .applicability import _register_finding_details

REPORT_FORMATS = ("pdf", "docx", "csv")
CSV_COLUMNS = ["Advisory", "CVE", "Verdict", "Asset", "Finding or reason"]
TIMELINE_MAX = 15  # newest events kept in the report's short timeline

_STATUS = {"open": "Open", "resolved": "Resolved", "not_applicable": "Not applicable",
           "pending": "Waiting for review"}
_EVENT = {"confirmed": "Confirmed", "bridged": "Tracked in register", "rechecked": "Re-checked",
          "updated": "Updated", "status_change": "Status changed"}
_INGEST = {"upload": "Uploaded", "scrape": "Ingested", "api": "Synced", "manual": "Added"}


def _cell(v: Any) -> str:
    """One markdown table cell: no pipes or line breaks to split it."""
    return " ".join(str(v if v is not None else "").replace("|", "/").split())


def _table(headers: List[str], rows: List[List[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def _when(iso: Optional[str], with_time: bool = True) -> str:
    if not iso:
        return "not stated"
    return iso[:16].replace("T", " ") + " UTC" if with_time else iso[:10]


def _event_text(e: Dict[str, Any]) -> str:
    d = e.get("detail") or {}
    if e.get("event") == "ingested":
        label = _INGEST.get(d.get("origin") or "", "Synced")
    else:
        label = _EVENT.get(e.get("event") or "", str(e.get("event") or ""))
    if e.get("event") == "rechecked":
        label += f": {d.get('affected', 0)} of {d.get('total', 0)} assets affected"
        if d.get("possible"):
            label += f", {d['possible']} possibly"
    who = f" by {e['actor']}" if e.get("actor") else ""
    return f"{_when(e.get('at'))}: {label}{who}"


def _findings(db: Session, tenant_id: int, cves: List[Dict[str, Any]]) -> Dict[Tuple[str, int], str]:
    """(cve_id, asset_id) -> the open register finding that made the asset affected."""
    details: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for c in cves:
        aff = set(c["applicability"]["affected_asset_ids"])
        for d in _register_finding_details(db, tenant_id, c["cve_id"], aff) if aff else []:
            details.setdefault((c["cve_id"], d["asset_id"]), []).append(d)
    ids = {d["vulnerability_id"] for ds in details.values() for d in ds}
    vulns = ({v.id: v for v in db.query(Vulnerability).filter(Vulnerability.id.in_(ids)).all()}
             if ids else {})
    out: Dict[Tuple[str, int], str] = {}
    for key, ds in details.items():
        parts = []
        for d in ds:
            v = vulns.get(d["vulnerability_id"])
            ref = (v.vuln_id if v is not None and v.vuln_id else f"finding #{d['vulnerability_id']}")
            title = f" {v.title}" if v is not None and v.title else ""
            parts.append(f"{ref}{title} ({d['severity'] or 'severity not set'})")
        out[key] = "; ".join(parts)
    return out


def advisory_rows(db: Session, tenant_id: int, adv: Dict[str, Any]) -> List[List[str]]:
    """One row per (CVE, asset): affected rows with their finding, then possibly-affected
    rows with their reason. Same shape as CSV_COLUMNS."""
    found = _findings(db, tenant_id, adv.get("cves") or [])
    rows: List[List[str]] = []
    for c in adv.get("cves") or []:
        for a in c["applicability"]["affected_assets"]:
            rows.append([adv["title"], c["cve_id"], "Affected", a["name"],
                         found.get((c["cve_id"], a["id"]), "An open finding for this CVE is on this asset")])
    for c in adv.get("cves") or []:
        for a in c["applicability"]["possible_assets"]:
            rows.append([adv["title"], c["cve_id"], "Possibly affected", a["name"],
                         a.get("reason") or "The affected product is installed"])
    return rows


def _advisory_markdown(adv: Dict[str, Any], rows: List[List[str]], now: datetime) -> str:
    cves = adv.get("cves") or []
    aff = [r for r in rows if r[2] == "Affected"]
    pos = [r for r in rows if r[2] == "Possibly affected"]
    md = [
        f"Generated {now:%Y-%m-%d %H:%M} UTC from live data. Download it again for the latest picture.",
        "",
        f"- **Source:** {adv.get('source_name') or 'not stated'}"
        + (f" ({adv['external_id']})" if adv.get("external_id") else ""),
        f"- **Published:** {_when(adv.get('published_at'), with_time=False)}",
        f"- **Severity:** {(adv.get('severity') or 'not stated').capitalize()}",
        f"- **Status:** {_STATUS.get(adv.get('status') or '', adv.get('status') or 'unknown')}",
        f"- **Assets affected:** {adv.get('asset_affected_count', 0)} of {adv.get('asset_total_count', 0)} checked"
        + (f"; {adv['asset_possible_count']} more possibly affected (not counted as affected)"
           if adv.get("asset_possible_count") else ""),
        "",
        f"## CVEs ({len(cves)})",
        "",
        _table(["CVE", "Product", "Affected versions", "Severity", "Affected", "Possibly"],
               [[c["cve_id"], c.get("affected_product") or "", c.get("affected_versions") or "",
                 c.get("severity") or "", c["applicability"]["affected_count"],
                 c["applicability"]["possible_count"]] for c in cves])
        if cves else "This advisory names no CVEs.",
        "",
        "## Affected assets",
        "",
        "These assets have an open finding for one of the advisory's CVEs.",
        "",
        _table(["Asset", "CVE", "Finding that matched"], [[r[3], r[1], r[4]] for r in aff])
        if aff else "No asset is affected right now.",
        "",
        "## Possibly affected assets",
        "",
        "These assets have the affected product installed but no finding yet. They are not counted as affected.",
        "",
        _table(["Asset", "CVE", "Why"], [[r[3], r[1], r[4]] for r in pos])
        if pos else "No asset is possibly affected right now.",
        "",
        "## Timeline",
        "",
    ]
    events = (adv.get("history") or [])[-TIMELINE_MAX:]
    md += [f"- {_event_text(e)}" for e in events] or ["No events recorded yet."]
    return "\n".join(md)


def build_advisory_report(db: Session, tenant_id: int, adv: Dict[str, Any], fmt: str,
                          now: Optional[datetime] = None) -> Tuple[bytes, str, str]:
    """(bytes, media_type, extension) for one advisory's live report. ValueError on a bad fmt."""
    if fmt not in REPORT_FORMATS:
        raise ValueError(f"Unsupported format '{fmt}'. Use one of: {', '.join(REPORT_FORMATS)}")
    now = now or datetime.now(timezone.utc)
    rows = advisory_rows(db, tenant_id, adv)
    return build_export(fmt, title=adv["title"], content=_advisory_markdown(adv, rows, now),
                        table={"columns": CSV_COLUMNS, "example_rows": rows})


def build_match_session_document(s: Any, fmt: str) -> Tuple[bytes, str, str]:
    """A saved match run as PDF / Word. It is a point-in-time snapshot, and says so."""
    report = s.result or {}
    sm = report.get("summary") or {}
    matched = [[m.get("cve_id"), m.get("advisory_title") or "", a.get("name"), a.get("severity") or ""]
               for m in report.get("matched", []) for a in m.get("assets", [])]
    missing = report.get("not_found", [])
    created = s.created_at.isoformat() if s.created_at else None
    md = [
        f"Match run on {_when(created)}" + (f" by {s.actor_name}" if s.actor_name else "")
        + ". This is the saved result of that run; run the match again for current data.",
        "",
        f"- **CVEs checked:** {sm.get('cves_checked', 0)}",
        f"- **Found on your assets:** {sm.get('matched', 0)}",
        f"- **Not found:** {sm.get('not_found', 0)}",
        f"- **Assets in scope:** {sm.get('scope_size', 0)}",
        "",
        "## Found on your assets",
        "",
        _table(["CVE", "Advisory", "Asset", "Severity"], matched) if matched
        else "No checked CVE was found on any asset in scope.",
        "",
        "## Not found",
        "",
    ]
    md += [f"- {n.get('cve_id')}" + (f" ({n['advisory_title']})" if n.get("advisory_title") else "")
           for n in missing] or ["Every checked CVE was found."]
    return build_export(fmt, title=s.label or f"Match #{s.id}", content="\n".join(md))
