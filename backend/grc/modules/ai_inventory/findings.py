"""AI findings (F8) through the pentest writer (_write_rows + _dedup_findings), so they land in the
Vulnerabilities register like every other finding. Linked to the tracked child when the item is tracked,
otherwise to the host; the host is always in affected_host.

Definitions:
  EXPOSED     high    an AI runtime listens on a non-loopback address
  UNAPPROVED  low     an AI tool nobody approved (rejected -> medium). Network / identity sightings: rejected only.
  MCP_SHELL   high    an MCP server that gives the AI client a shell or the file system
  IDENTITY_UNAPPROVED  medium  a rejected AI app granted in an identity directory (on the connector's asset)
Repo items (F15): UNAPPROVED-AI-SDK (repo_scan.sdk_finding_rows) is written here because it follows the
approval; the scan-time repo findings (keys, pickles, MCP, model files) ride the repo arsenal's rows.
Cloud resources (F14, source cloud:ai), one finding per resource, or per account / region when the setting
lives there (scope_id), resource id in the evidence:
  PUBLIC_ENDPOINT  high    the AI endpoint accepts traffic from the public internet
  NO_GUARDRAIL     medium  a model deployment / agent with no content filter or guardrail
  KEY_AUTH         medium  key (local) authentication is enabled next to Entra ID / IAM
  LOGGING_OFF      low     prompts / invocations are not logged
Only a measured value raises one (None = not measured, never a finding).
LLM evaluations (F17, source eval:ai), one finding per item:
  EVAL_GATE  medium  a model on the item failed its latest evaluation gate (bias / toxicity failed -> high);
                     closed when every model's latest evaluation passes
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from .catalogue import CATEGORIES, exposed_listens, mcp_is_shell

AI_FINDING_SOURCES = ("agent:ai", "agentless:ai", "probe:ai", "netflow:ai", "identity:ai", "cloud:ai", "eval:ai")
# identity:ai findings sit on an identity connector's asset and are synced from the directory, not the host
HOST_FINDING_SOURCES = tuple(s for s in AI_FINDING_SOURCES if s != "identity:ai")
IDENTITY_DEF = "IDENTITY_UNAPPROVED"
EVAL_DEF = "EVAL_GATE"
_LABEL_ORDER = ("agent", "agentless", "probe", "netflow", "identity")
_SAAS_ONLY = {"netflow", "identity"}
# Categories that are tools someone chose to install or use (approval applies). Libraries, model files,
# MCP configs and GPUs are facts about a host, not tools to approve.
TOOL_CATEGORIES = {"local_model_server", "ai_web_ui", "desktop_app", "coding_tool", "ide_extension",
                   "browser_extension", "cloud_ai_service"}
_SEVERITY = {"EXPOSED": "high", "MCP_SHELL": "high"}


def vuln_id(host_id: int, definition: str, key: str) -> str:
    digest = hashlib.sha1(f"{definition}|{key}".encode("utf-8", "replace")).hexdigest()[:12]
    return f"AGENT-AI-{host_id}-{digest}"


def approval_status(item: Dict[str, Any]) -> str:
    """The item's approval status (stamped as {status, conditions}; a bare string is read too)."""
    a = item.get("approval")
    s = a.get("status") if isinstance(a, dict) else a
    return s if s in ("approved", "approved_with_conditions", "rejected", "unreviewed") else "unreviewed"


def rejection_reason(item: Dict[str, Any]) -> Optional[str]:
    """Why the item's tool was rejected (the decision's text), None when it is not rejected or no reason was kept."""
    a = item.get("approval")
    return (a.get("conditions") or None) if isinstance(a, dict) and a.get("status") == "rejected" else None


def finding_label(item: Dict[str, Any], host_pp: Dict[str, Any]) -> Optional[str]:
    """The source a finding is filed under: the strongest collector that saw the item. Derived-only items
    take the host's collector (agent when it reports, else agentless). Network / identity sightings label an
    item only when no host collector saw it, so traffic to a tool that is also installed never turns its
    host finding into a SaaS-only one. None = no findings from here."""
    srcs = set((item.get("sources") or {}).keys())
    for s in ("agent", "agentless", "probe"):
        if s in srcs:
            return s
    if "inventory" in srcs:
        return "agent" if isinstance(host_pp.get("agent"), dict) else "agentless"
    return next((s for s in _LABEL_ORDER if s in _SAAS_ONLY and s in srcs), None)


def _row(host_id: int, host_label: str, item: Dict[str, Any], label: str, definition: str, severity: str,
         title: str, evidence: str, recommendation: str, port: Optional[int] = None) -> Dict[str, Any]:
    component = " ".join(x for x in (item.get("name"), item.get("version")) if x)[:255]
    fields = {"title": title[:500], "severity": severity, "affected_host": (host_label or "")[:255],
              "evidence": evidence[:4000], "description": evidence[:4000], "recommendation": recommendation,
              "status": "open", "source": f"{label}:ai", "plugin_family": "AI Discovery",
              "affected_component": component or None}
    if port:
        fields["affected_port"] = port
    return {"vid": vuln_id(host_id, definition, item["key"]), "kind": "network", "source_slug": "ai",
            "title": fields["title"], "affected_url": None, "affected_component": fields["affected_component"],
            "affected_port": port, "cve_id": None, "fields": fields}


def finding_rows(host_id: int, host_label: str, item: Dict[str, Any], label: str) -> List[Dict[str, Any]]:
    """Rows for one present item (pure, no DB)."""
    if item.get("status") == "removed":
        return []
    name = item.get("name") or item["key"]
    users = item.get("users") or []
    who = f" (users: {', '.join(users[:5])}{' and more' if len(users) > 5 else ''})" if users else ""
    rows: List[Dict[str, Any]] = []
    saas_only = label in _SAAS_ONLY   # finding_label picks netflow / identity only when no host collector saw it
    if item.get("exposed") and not saas_only:
        open_ = exposed_listens(item["key"], item.get("listen"))
        port = open_[0]["port"] if open_ else None
        where = ", ".join(f"{l.get('bind') or 'network'}:{l['port']}" for l in open_) or "a network address"
        rows.append(_row(host_id, host_label, item, label, "EXPOSED", "high",
                         f"AI runtime exposed on the network: {name}",
                         f"{name} on {host_label} listens on {where} (seen by {label}). Local AI APIs usually have "
                         f"no authentication, so anyone who can reach the port can use, pull or delete its models.",
                         "Bind the service to 127.0.0.1 (for Ollama: OLLAMA_HOST=127.0.0.1) or put it behind an "
                         "authenticating proxy and a host firewall rule.", port))
    approval = approval_status(item)
    if item.get("category") in TOOL_CATEGORIES and approval not in ("approved", "approved_with_conditions") \
            and (approval == "rejected" or not saas_only):
        sev = "medium" if approval == "rejected" else "low"
        state = "rejected" if approval == "rejected" else "not reviewed"
        cat = CATEGORIES.get(item.get("category"), "AI tool").lower()
        reason = rejection_reason(item)
        rows.append(_row(host_id, host_label, item, label, "UNAPPROVED", sev,
                         f"{'Rejected' if approval == 'rejected' else 'Unapproved'} AI tool: {name}",
                         f"{name} ({cat}) is in use on {host_label}{who}; its approval is {state}"
                         f"{f' — reason: {reason}' if reason else ''}.",
                         f"Remove {name} from {host_label}: it is rejected. To allow it, change its decision in "
                         f"AI Observability > AI tools." if approval == "rejected" else
                         "Review the tool in AI Observability > AI tools: approve it (with conditions if needed) or "
                         "reject it and remove it from the host.", None))
    shell = [m for m in item.get("mcp_servers") or [] if mcp_is_shell(m)]
    if shell and not saas_only:
        names = ", ".join(sorted({m.get("name") or m.get("command") or "?" for m in shell}))[:500]
        rows.append(_row(host_id, host_label, item, label, "MCP_SHELL", "high",
                         f"AI agent tool with shell or file access: {name}",
                         f"{name} on {host_label} is configured with MCP server(s) that give the AI a shell or the "
                         f"file system: {names}.",
                         "Remove the MCP server, or limit it to a sandbox directory / read-only tools and require "
                         "confirmation for every call.", None))
    return rows


# definition, severity, resource field, value that raises it, scoped (account / region setting), title, fix
_CLOUD_DEFS = (
    ("PUBLIC_ENDPOINT", "high", "public_network_access", True, True, "Cloud AI endpoint open to the internet",
     "Disable public network access and reach the service through a private endpoint / VPC (Azure: Networking > "
     "Disabled + private endpoint; Vertex: private endpoint or Private Service Connect), or at least restrict it "
     "to known networks."),
    ("NO_GUARDRAIL", "medium", "guardrail_attached", False, False, "Cloud AI model without a content filter",
     "Attach a guardrail / content filter that blocks harmful content and prompt attacks (Azure: a blocking "
     "content filter policy on the deployment; Bedrock: a guardrail on the agent)."),
    ("KEY_AUTH", "medium", "key_auth_enabled", True, True, "Cloud AI service accepts API keys",
     "Disable key (local) authentication so every call is made with an Entra ID / IAM identity "
     "(Azure: disableLocalAuth=true), and rotate the existing keys."),
    ("LOGGING_OFF", "low", "logging_enabled", False, True, "Cloud AI calls are not logged",
     "Turn on request logging (Azure: a diagnostic setting for the account; Bedrock: model invocation logging; "
     "SageMaker: endpoint data capture; Vertex: request-response logging) so AI use can be investigated."),
)


def cloud_finding_rows(host_id: int, host_label: str, item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Rows for one cloud item's resources (pure, no DB)."""
    if item.get("status") == "removed":
        return []
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for r in item.get("resources") or []:
        for d in _CLOUD_DEFS:
            if r.get(d[2]) is d[3]:
                scope = (r.get("scope_id") if d[4] else None) or r.get("resource_id")
                groups.setdefault((d, scope), []).append(r)
    rows = []
    for (d, scope), rs in groups.items():
        r0 = rs[0]
        label = (r0.get("scope_name") if d[4] and r0.get("scope_id") else None) or r0.get("name") or scope
        where = f" ({r0['region']})" if r0.get("region") else ""
        names = ", ".join(sorted({x.get("name") or x["resource_id"] for x in rs}))[:600]
        evidence = (f"{item.get('name') or item['key']} on {host_label}: {label}{where}, resource {scope}. "
                    f"{d[5]} ({d[2]} = {str(d[3]).lower()}). Affected: {names}.")
        pseudo = {**item, "key": f"{item['key']}|{scope}", "name": f"{label}{where}"[:200], "version": None}
        row = _row(host_id, host_label, pseudo, "cloud", d[0], d[1], f"{d[5]}: {label}{where}", evidence, d[6])
        row["fields"]["affected_component"] = row["affected_component"] = (scope or "")[:255] or None
        rows.append(row)
    return rows


def _limit(direction: str, threshold: Any) -> str:
    return f"{'at most' if direction == 'lower' else 'at least'} {threshold}"


def eval_finding_rows(host_id: int, host_label: str, item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The gate finding for an item whose models failed their latest LLM evaluation (pure, no DB)."""
    if item.get("status") == "removed":
        return []
    failing = {m: r for m, r in (item.get("evaluations") or {}).items() if isinstance(r, dict) and r.get("gate") == "fail"}
    if not failing:
        return []
    name = item.get("name") or item["key"]
    sev = "high" if any(r.get("severity") == "high" for r in failing.values()) else "medium"
    lines = []
    for model, r in sorted(failing.items()):
        th, means = r.get("thresholds") or {}, r.get("means") or {}
        parts = [f"{n} {means.get(n)} (needs {_limit(*(th.get(n) or ['higher', '?']))})" for n in r.get("failed_names") or []]
        lines.append(f"{model}: experiment \"{r.get('name')}\" (#{r.get('experiment_id')}, {r.get('evaluated_at')}) "
                     f"failed on {', '.join(parts) or 'its thresholds'}.")
    row = _row(host_id, host_label, item, "eval", EVAL_DEF, sev, f"LLM failed evaluation gate: {name}",
               f"{name} on {host_label}: " + " ".join(lines),
               "Open the experiment in AI Governance > LLM Evaluations and review the failing prompts. Fix the model, "
               "its system prompt or its guardrails (or stop using it), then run the evaluation again: the finding "
               "closes when the next evaluation of the model passes.")
    return [row]   # family "AI Discovery" like the item's other findings, so the AI item drawer counts it


def identity_row(asset_id: int, asset_label: str, key: str, name: str, directory: str, org_wide: bool,
                 reason: Optional[str] = None) -> Dict[str, Any]:
    """The finding for a rejected AI app that people were granted in an identity directory, filed on the
    directory connector's asset. Its own definition, so it never shares a vuln_id with a host finding."""
    item = {"key": key, "name": name}
    who = "An administrator consented for every user." if org_wide else "People signed in to it with company accounts."
    return _row(asset_id, asset_label, item, "identity", IDENTITY_DEF, "medium",
                f"Rejected AI app granted in {directory}: {name}",
                f"{name} has access to accounts in {directory}. {who} Its approval in AI inventory is rejected"
                f"{f' — reason: {reason}' if reason else ''}.",
                f"Revoke the app's access in {directory} (remove its consent grants / user assignments), or change "
                f"its approval in AI inventory.", None)


def close_stale_ai_findings(db, tenant_id: int, host_id: int, keep: set, sources: tuple = AI_FINDING_SOURCES,
                            only: Optional[set] = None, patterns: Optional[List[str]] = None) -> int:
    """Close every open AI finding of this host whose vuln_id is not in `keep` (its condition is no longer
    true on the host's latest stored state), including the host's last one. `sources` limits it to the findings
    one collector owns; `only` limits it to those vuln_ids; `patterns` = vuln_id LIKE patterns (default: the
    host's AGENT-AI findings). Decision states (accepted, false positive, ...) are left alone; a later re-sight
    reopens through _upsert_vuln. Commits only when it closed something. Returns the count closed."""
    from sqlalchemy import or_
    from grc.models import Vulnerability as _V
    from grc.modules.pentest.service import _CLOSED_STATUSES
    patterns = patterns or [f"AGENT-AI-{int(host_id)}-%"]
    open_ = (db.query(_V).filter(_V.tenant_id == tenant_id, or_(*[_V.vuln_id.like(p) for p in patterns]),
                                 _V.source.in_(tuple(sources)), _V.status.notin_(tuple(_CLOSED_STATUSES)))
             .all())
    stale = [v for v in open_ if v.vuln_id not in keep and (only is None or v.vuln_id in only)]
    now = datetime.utcnow()
    for v in stale:
        v.status = "auto_closed_fixed"
        v.scanner_status = "not-detected"
        v.closed_at = now
        v.resolved_at = now
        v.closed_by = "AI_DISCOVERY"
        v.closure_evidence = {"basis": "ai_condition_no_longer_true", "asset_id": host_id,
                              "closed_at": now.isoformat() + "Z"}
    if stale:
        db.commit()
    return len(stale)


def sync_findings(db, tenant_id: int, host, items: List[Dict[str, Any]], tracked: Dict[str, int]) -> int:
    """Write the current AI findings of one host, then close every one whose condition no longer holds
    (close_stale_ai_findings: runs even when no rows remain). May commit. Returns rows written."""
    from grc.modules.pentest import service as _pt
    from .repo_scan import SOURCE as REPO_SOURCE, sdk_finding_rows, sdk_vid_pattern
    pp = host.platform_properties if isinstance(host.platform_properties, dict) else {}
    host_label = host.host_name or host.ip_address or host.name or f"asset-{host.id}"
    by_target: Dict[int, List[Dict[str, Any]]] = {}
    for it in items:
        label = finding_label(it, pp)
        rows = (finding_rows(host.id, host_label, it, label) if label else []) + sdk_finding_rows(host.id, host_label, it)
        if "cloud" in (it.get("sources") or {}):
            rows += cloud_finding_rows(host.id, host_label, it)
        rows += eval_finding_rows(host.id, host_label, it)
        if rows:
            by_target.setdefault(tracked.get(it["key"]) or host.id, []).extend(rows)
    written = 0
    keep = set()
    for target, rows in by_target.items():
        rows = _pt._dedup_findings(rows)
        keep.update(r["vid"] for r in rows)
        written += _pt._write_rows(db, tenant_id, target, rows)
    close_stale_ai_findings(db, tenant_id, host.id, keep, HOST_FINDING_SOURCES + (REPO_SOURCE,),
                            patterns=[f"AGENT-AI-{int(host.id)}-%", sdk_vid_pattern(host.id)])
    try:   # a rejected tool still on the PC -> its Help Desk ticket; never fails the findings above
        from .tickets import sync_rejected_tickets
        sync_rejected_tickets(db, host, items, keep)
    except Exception:  # noqa: BLE001
        db.rollback()
        logging.getLogger(__name__).warning("AI rejected-tool tickets not synced for asset %s", host.id, exc_info=True)
    return written
