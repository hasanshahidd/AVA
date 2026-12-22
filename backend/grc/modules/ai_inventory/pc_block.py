"""Block a rejected AI tool on PCs (AI governance gap 5).

Tenant switch Tenant.settings["ai_block_rejected_on_pcs"] (off by default). When it is on, every AI tool whose decision
on a PC is "rejected" (a per-PC exception, else the decision for the whole organization), and whose decision did not
untick "Also block on PCs", is sent to that PC's agent with the job poll (GET /agents/jobs "ai_block"). The list is
the whole wanted state: a tool approved again, an unticked box or the switch turned off drops it, and the agent then
removes its block.

The Windows agent (1.5.0+) stops the tool's processes and adds one outbound Windows Firewall block rule per program,
named CAIVA-AI-Block-<key>; it never uninstalls or deletes files. Linux and macOS agents (1.5.1+) block only when the
second switch Tenant.settings["ai_block_on_linux_mac"] is on too (off by default; sent to the agent as "ai_block_unix"):
they stop the tool's processes and remove the execute permission from its program files, putting the exact mode back on
unblock (no per-program outbound firewall exists there). An agentless PC only reports: an agentless scan cannot block. Each block and unblock a PC reports is
audit-logged. The rejected tools' web domains export as a CSV block list for the bank's proxy.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from .approval import ApprovalMap, approval_map
from .catalogue import entry
from .models import AiApproval, AiPcBlock

SETTING = "ai_block_rejected_on_pcs"
SETTING_UNIX = "ai_block_on_linux_mac"
AGENT_MIN = (1, 5, 0)          # first agent that blocks (Windows)
UNIX_MIN = (1, 5, 1)           # first agent that blocks on Linux and macOS
DENY_MIN = (1, 5, 4)           # first agent that also denies the program the right to run on Windows ("keep stopped")
DENY_RUN = "deny_run"
# needs_admin (1.5.4): the agent does not run as administrator / LocalSystem / root, so it could not block
STATES = ("blocked", "unblocked", "failed", "not_supported", "not_found", "needs_admin")
_AUDITED = {"blocked": "ai_inventory.pc_block", "failed": "ai_inventory.pc_block", "needs_admin": "ai_inventory.pc_block",
            "unblocked": "ai_inventory.pc_unblock"}
MAX_RESULTS = 200

NO_AGENT = "An agentless scan cannot block programs. Install the CAIVA agent on this PC to block it."
OLD_AGENT = "The agent on this PC is older than 1.5.0. It blocks once it updates."
UNIX_OFF = ("Blocking on Linux and Mac is off. Turn on \"Also block on Linux and Mac\" in Discovery settings to block "
            "it on this computer.")
OLD_UNIX = "The agent on this Linux or Mac computer is older than 1.5.1. It blocks once it updates."
WAITING = "Waiting for the PC. Its agent checks in every 15 seconds while it is on."
REMOVING = "No longer blocked here. Waiting for the PC to remove the block."


def enabled(db: Session, tenant_id: int, setting: str = SETTING) -> bool:
    from grc.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return bool(t and (t.settings or {}).get(setting) is True)


def unix_enabled(db: Session, tenant_id: int) -> bool:
    """ "Also block on Linux and Mac": the job poll's "ai_block_unix"; a 1.5.1 Linux/macOS agent blocks only when it
    is true (an older server never sends it, so such an agent never blocks by mistake)."""
    return enabled(db, tenant_id, SETTING_UNIX)


def _blockable(key: str) -> bool:
    """A tool the agent can recognise as running programs (a library or a model file has no process)."""
    e = entry(key)
    return bool(e and e.get("procs") and e["category"] not in ("gpu", "model_file"))


def _decision(amap: ApprovalMap, key: str, host_id: Optional[int]) -> Optional[AiApproval]:
    """The decision row that applies on the host: its own exception, else the whole organization's."""
    row = amap.get((key, host_id)) if host_id is not None else None
    if row is None or row.status == "unreviewed":
        row = amap.get((key, None))
    return row if row is not None and row.status != "unreviewed" else None


def wanted_keys(db: Session, tenant_id: int, host_id: Optional[int], amap: Optional[ApprovalMap] = None,
                on: Optional[bool] = None) -> List[str]:
    """The catalogue keys the host's agent must block now (empty when the switch is off)."""
    if not (enabled(db, tenant_id) if on is None else on):
        return []
    amap = approval_map(db, tenant_id) if amap is None else amap
    out = []
    for key in sorted({k for k, _ in amap}):
        row = _decision(amap, key, host_id)
        if row is not None and row.status == "rejected" and row.block_on_pcs is not False and _blockable(key):
            out.append(key)
    return out


def _version_tuple(v: Optional[str]) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in (v or "").split("."))


def wanted_for_agent(db: Session, agent) -> Optional[List[Dict[str, str]]]:
    """The job poll's "ai_block" list for this agent, or None (field left out: the agent changes nothing) when the
    agent cannot block or the list could not be read. Never [] on an error: [] tells the agent to unblock everything."""
    if not agent.asset_id or _version_tuple(agent.agent_version) < AGENT_MIN:
        return None
    try:
        with db.begin_nested():
            amap = approval_map(db, agent.tenant_id)
            keys = wanted_keys(db, agent.tenant_id, agent.asset_id, amap)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).warning("AI block list not read for agent %s", agent.id, exc_info=True)
        return None
    deny = _version_tuple(agent.agent_version) >= DENY_MIN   # older agents never get "mode" (they would ignore it anyway)
    out = []
    for k in keys:
        item = {"key": k, "name": entry(k)["name"]}
        if deny and getattr(_decision(amap, k, agent.asset_id), "block_mode", None) == DENY_RUN:
            item["mode"] = DENY_RUN
        out.append(item)
    return out


def _clean(r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One agent result, or None when it is not one we accept (unknown key or state)."""
    key = str(r.get("key") or "").strip().lower()
    state = str(r.get("state") or "")
    if entry(key) is None or state not in STATES:
        return None
    progs = r.get("programs") if isinstance(r.get("programs"), list) else []
    # file names only: drop anything that still carries a folder
    progs = sorted({str(p)[:120] for p in progs if isinstance(p, str) and p and "\\" not in p and "/" not in p})[:50]
    return {"key": key, "state": state, "detail": (str(r.get("detail") or "").strip()[:500] or None), "programs": progs}


def record_results(db: Session, agent, results: Iterable[Dict[str, Any]]) -> int:
    """Store what the PC's agent did; audit-log every change into blocked, failed or unblocked. Commits."""
    if not agent.asset_id:
        return 0
    from grc.models import ITAsset
    from grc.rich_audit import write_rich_audit_log
    host = db.query(ITAsset).filter(ITAsset.id == agent.asset_id, ITAsset.tenant_id == agent.tenant_id).first()
    pc = (host.host_name or host.name) if host else (agent.hostname or f"asset #{agent.asset_id}")
    now = datetime.utcnow()
    n = 0
    for raw in list(results)[:MAX_RESULTS]:
        r = _clean(raw) if isinstance(raw, dict) else None
        if r is None:
            continue
        row = (db.query(AiPcBlock).filter(AiPcBlock.tenant_id == agent.tenant_id, AiPcBlock.asset_id == agent.asset_id,
                                          AiPcBlock.catalogue_key == r["key"]).first())
        before = row.state if row else None
        if row is None:
            row = AiPcBlock(tenant_id=agent.tenant_id, asset_id=agent.asset_id, catalogue_key=r["key"])
            db.add(row)
        changed = (before, row.detail, row.programs) != (r["state"], r["detail"], r["programs"])
        row.state, row.detail, row.programs, row.agent_id, row.updated_at = (r["state"], r["detail"], r["programs"],
                                                                             agent.id, now)
        db.flush()
        n += 1
        action = _AUDITED.get(r["state"])
        if action and changed:
            name = entry(r["key"])["name"]
            what = {"blocked": f"Blocked {name} on {pc}", "failed": f"Could not block {name} on {pc}",
                    "needs_admin": f"Could not block {name} on {pc}: the agent needs administrator rights",
                    "unblocked": f"Removed the block on {name} from {pc}"}[r["state"]]
            if r["programs"]:
                what += f" ({', '.join(r['programs'])})"
            write_rich_audit_log(db=db, tenant_id=agent.tenant_id, user_id=None, action=action,
                                 resource_type="ai_pc_block", resource_id=row.id, resource_name=name,
                                 resource_url=f"/assets/{agent.asset_id}",
                                 summary=what + (f": {r['detail']}" if r["detail"] and r["state"] == "failed" else ""),
                                 before={"state": before}, after={"state": r["state"], "detail": r["detail"]},
                                 snapshot={"catalogue_key": r["key"], "asset_id": agent.asset_id, "agent_id": agent.id,
                                           "programs": r["programs"]})
    db.commit()
    return n


def _agents_by_asset(db: Session, tenant_id: int, asset_ids: List[int]) -> Dict[int, Any]:
    """The newest not-revoked agent of each asset."""
    from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
    if not asset_ids:
        return {}
    rows = (db.query(ComplianceAgent).filter(ComplianceAgent.tenant_id == tenant_id,
                                             ComplianceAgent.asset_id.in_(asset_ids),
                                             ComplianceAgent.status != "revoked")
            .order_by(ComplianceAgent.last_heartbeat_at.is_(None), ComplianceAgent.last_heartbeat_at.desc()).all())
    out: Dict[int, Any] = {}
    for a in rows:
        out.setdefault(a.asset_id, a)
    return out


def _cannot_block(agent, unix_on: bool) -> Optional[str]:
    """Why this PC's agent does not block, or None when it does."""
    if agent is None:
        return NO_AGENT
    version = _version_tuple(agent.agent_version)
    if version < AGENT_MIN:
        return OLD_AGENT
    if (agent.os_family or "").lower() in ("windows", ""):
        return None
    if version < UNIX_MIN:
        return OLD_UNIX
    return None if unix_on else UNIX_OFF


def _pc_state(wanted: bool, row: Optional[AiPcBlock], agent, unix_on: bool = False) -> Optional[Dict[str, Any]]:
    """What the screen shows for one tool on one PC, or None (nothing to show)."""
    blocked_here = row is not None and row.state in ("blocked", "failed")
    if not wanted:
        return {"state": "pending", "detail": REMOVING} if blocked_here else None
    reason = _cannot_block(agent, unix_on)
    if reason is not None:
        # e.g. the Linux/Mac switch was turned off: the agent removes what it did
        return {"state": "pending", "detail": REMOVING} if blocked_here else {"state": "not_supported", "detail": reason}
    if row is not None and row.state not in ("unblocked", "not_supported"):
        return {"state": row.state, "detail": row.detail}
    return {"state": "pending", "detail": WAITING}


def pc_status(db: Session, tenant_id: int, key: Optional[str] = None, asset_id: Optional[int] = None) -> Dict[str, Any]:
    """Per PC, per tool: blocked / failed / not supported / not found / pending. One tool across the PCs that have it
    (key), or every blocked tool of one PC (asset_id)."""
    from .service import hosts_with_ai
    key = (key or "").strip().lower() or None
    on = enabled(db, tenant_id)
    unix_on = enabled(db, tenant_id, SETTING_UNIX)
    amap = approval_map(db, tenant_id)
    rows_q = db.query(AiPcBlock).filter(AiPcBlock.tenant_id == tenant_id)
    if key:
        rows_q = rows_q.filter(AiPcBlock.catalogue_key == key)
    if asset_id is not None:
        rows_q = rows_q.filter(AiPcBlock.asset_id == asset_id)
    rows = {(r.asset_id, r.catalogue_key): r for r in rows_q.all()}
    hosts = hosts_with_ai(db, tenant_id, [asset_id] if asset_id is not None else None)
    names = {h.id: (h.host_name or h.name) for h in hosts}
    pairs = set(rows)
    for h in hosts:
        for it in h.platform_properties.get("ai_items") or []:
            if it.get("key") and (key is None or it["key"] == key) and it.get("status", "present") == "present":
                pairs.add((h.id, it["key"]))
    missing = {a for a, _ in pairs} - set(names)
    if missing:
        from grc.models import ITAsset
        names.update({a.id: (a.host_name or a.name) for a in
                      db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id.in_(missing)).all()})
    agents = _agents_by_asset(db, tenant_id, sorted({a for a, _ in pairs}))
    wanted_by: Dict[int, set] = {}
    out = []
    for aid, k in sorted(pairs, key=lambda p: ((names.get(p[0]) or "").lower(), p[1])):
        if aid not in wanted_by:
            wanted_by[aid] = set(wanted_keys(db, tenant_id, aid, amap, on))
        row = rows.get((aid, k))
        st = _pc_state(k in wanted_by[aid], row, agents.get(aid), unix_on)
        if st is None:
            continue
        out.append({"host_asset_id": aid, "host_name": names.get(aid), "key": k, "name": (entry(k) or {}).get("name", k),
                    **st, "programs": (row.programs if row else None) or [],
                    "updated_at": row.updated_at.isoformat() if row and row.updated_at and st["state"] == row.state else None})
    dec = _decision(amap, key, None) if key else None
    rejected = dec is not None and dec.status == "rejected"
    return {"enabled": on, "unix_enabled": unix_on, "blockable": _blockable(key) if key else None,
            "block_on_pcs": (dec.block_on_pcs is not False) if rejected else None,
            "block_mode": dec.block_mode if rejected else None, "pcs": out}


# Catalogue domains that also carry the vendor's API (api.openai.com, api.anthropic.com...). Rejecting the chat app must not
# cut the bank's apps or the AI gateway off the API, so the proxy list names the chat host instead (None: covered elsewhere).
API_PARENT_TO_CHAT = {"openai.com": None, "anthropic.com": None, "generativelanguage.googleapis.com": None,
                      "mistral.ai": "chat.mistral.ai", "deepseek.com": "chat.deepseek.com"}


def blocklist_csv(db: Session, tenant_id: int) -> str:
    """The web domains of every AI tool rejected for the whole organization, one row per domain, for a proxy block list.
    Per-PC rejections are left out: a proxy rule applies to everyone."""
    amap = approval_map(db, tenant_id)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["domain", "ai_tool", "catalogue_key", "provider", "reason", "rejected_at"])
    seen = set()
    for (key, asset), row in sorted(amap.items(), key=lambda kv: kv[0][0]):
        e = entry(key)
        if asset is not None or row.status != "rejected" or e is None:
            continue
        for d in e["domains"]:
            d = API_PARENT_TO_CHAT.get(d, d)
            if d is None or d in seen:
                continue
            seen.add(d)
            w.writerow([d, e["name"], key, e["provider"], _cell(row.conditions),
                        row.decided_at.strftime("%Y-%m-%d %H:%M UTC") if row.decided_at else ""])
    return buf.getvalue()


def _cell(s: Optional[str]) -> str:
    """A CSV cell a spreadsheet will not run as a formula."""
    s = (s or "").replace("\r", " ").replace("\n", " ")
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t") else s
