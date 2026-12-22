"""Websites and browser extensions the organization rejected, blocked in the PCs' browsers by browser policy.

Targets: "web_domain" (an exact host: the site and its subdomains) and "browser_extension" (an exact extension id;
Chrome / Edge ids are blocked, Firefox ids are reported "not in this version"). Stored in the same decision table as
software, keyed "web:<host>" / "ext:<id>"; keep_stopped means "block in the browsers".

A rejected site or extension is blocked on every PC the decision covers (organization-wide or one PC), not only where
it was seen: the policy also stops the next visit or install. Agent PCs (1.5.4+) get their whole list in the job poll
("br_block", each entry signed for that agent) and write the policy themselves (agent/sw_browser*.go); agentless PCs
get the same list through their login (agentless.py, kind "browser"). What was added is recorded on the PC itself, so
both methods find and undo exactly the same values; the organization's own policy values are never touched.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from . import signing
from .models import SoftwareBlock

TYPES = ("browser_extension", "web_domain")
PREFIX = {"browser_extension": "ext:", "web_domain": "web:"}
KIND = {"browser_extension": "extension", "web_domain": "domain"}
POLICY_KEY = "browser:policy"            # the agentless action row of one PC's whole browser list

_CHROMIUM_ID = re.compile(r"^[a-p]{32}$")
_FIREFOX_ID = re.compile(r"^(\{[0-9a-f-]{36}\}|[a-z0-9._+-]{1,80}@[a-z0-9.-]{1,80})$")
_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_IP = re.compile(r"^[0-9.]+$")

NO_METHOD_MAC = "Agentless browser blocking is for Windows and Linux PCs."
OLD_AGENT = "The agent on this PC is older than 1.5.4, which blocks in the browser. Update the agent."


def is_browser_key(key: str) -> bool:
    return key.startswith(("ext:", "web:"))


def check(target_type: str, raw: str) -> str:
    """The stored key ("ext:<id>" / "web:<host>"), or ValueError. Accepts the bare value or the stored key."""
    v = (raw or "").strip().lower()
    v = v[4:] if v.startswith(PREFIX[target_type]) else v
    if target_type == "web_domain":
        v = v.rstrip(".")
        if v.startswith("www."):
            v = v[4:]
        if len(v) > 253 or not _HOST.match(v) or _IP.match(v):
            raise ValueError("a website is an exact host name, like chatgpt.com")
    elif not (_CHROMIUM_ID.match(v) or _FIREFOX_ID.match(v)):
        raise ValueError("an extension is its exact id (32 letters a-p for Chrome / Edge)")
    return PREFIX[target_type] + v


def type_of(key: str) -> str:
    return "browser_extension" if key.startswith("ext:") else "web_domain"


def value_of(key: str) -> str:
    return key[4:]


def extension_name(db: Session, tenant_id: int, ext_id: str) -> Optional[str]:
    """The extension's name as a PC's browser read reported it, if any PC has it."""
    from sqlalchemy import String, cast
    from grc.models import ITAsset
    for (props,) in db.query(ITAsset.platform_properties).filter(
            ITAsset.tenant_id == tenant_id, cast(ITAsset.platform_properties, String).like(f"%{ext_id}%")).limit(20):
        for fact in ((props or {}).get("software_facts") or {}).values():
            data = (((fact or {}).get("properties") or {}).get("extensions") or {}).get("data")
            for e in data if isinstance(data, list) else []:
                if isinstance(e, dict) and str(e.get("id") or "").lower() == ext_id and e.get("name"):
                    return str(e["name"])[:200]
    return None


def display_name(db: Session, tenant_id: int, key: str) -> str:
    v = value_of(key)
    if key.startswith("ext:"):
        n = extension_name(db, tenant_id, v)
        return f"{n} ({v})" if n else f"Extension {v}"
    return v


# ─── which PCs and how ───────────────────────────────────────────────────────

def pcs(db: Session, tenant_id: int, asset_ids: Optional[Iterable[int]] = None) -> List[Any]:
    """The PCs a browser decision can reach: those with an active agent or a desktop / server OS."""
    from grc.models import ITAsset
    from grc.modules.ai_inventory import pc_block
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id)
    if asset_ids is not None:
        q = q.filter(ITAsset.id.in_(list(asset_ids)))
    hosts = q.all()
    agents = pc_block._agents_by_asset(db, tenant_id, [h.id for h in hosts])
    os_ok = ("windows", "linux", "ubuntu", "debian", "rhel", "centos", "rocky", "almalinux", "oraclelinux",
             "amazonlinux", "sles", "suse", "mac", "darwin")
    return [h for h in hosts if h.id in agents or (h.os_family or "").lower().startswith(os_ok)]


def plan_pcs(db: Session, tenant_id: int, key: str, asset_ids: Optional[Iterable[int]], not_rejected) -> List[Dict[str, Any]]:
    """Per PC: method and whether it can block, for the confirm step (same shape as software plans). not_rejected(id):
    None when the decision covers that PC, else why not."""
    from grc.modules.ai_inventory import pc_block
    from . import actions, agentless
    hosts = pcs(db, tenant_id, asset_ids)
    agents = pc_block._agents_by_asset(db, tenant_id, [h.id for h in hosts])
    now = datetime.utcnow()
    out = []
    for h in sorted(hosts, key=lambda x: (x.host_name or x.name or "").lower()):
        ag = agents.get(h.id)
        if ag is not None:
            via = "agent"
            why = (OLD_AGENT if pc_block._version_tuple(ag.agent_version) < actions.ACTION_MIN else
                   actions.NEEDS_ADMIN if ag.privileged is False else None)
        else:
            via, _t, _p, why = agentless.method(db, h)
            if via == "agent":
                via, why = None, actions.AGENT_INACTIVE
            elif via == "agentless" and (h.os_family or "").lower().startswith(("mac", "darwin")):
                via, why = None, NO_METHOD_MAC
        reason = why or not_rejected(h.id)
        out.append({"host_asset_id": h.id, "host_name": h.host_name or h.name, "via": via,
                    "os_family": ag.os_family if ag else h.os_family, "agent_version": ag.agent_version if ag else None,
                    "privileged": ag.privileged if ag else None, "online": actions._online(ag, now), "where": [],
                    "versions": [], "can": reason is None, "reason": reason, "note": None, "protected": False})
    return out


# ─── the PC's whole list ─────────────────────────────────────────────────────

def wanted_keys(db: Session, tenant_id: int, asset_id: int, rows=None) -> List[str]:
    """The browser keys blocked on this PC now (rejected + block in browsers, the PC's own decision first)."""
    from . import decisions
    rows = rows if rows is not None else decisions._rows(db, tenant_id)
    out = []
    for k in sorted({r.target_key for r in rows if is_browser_key(r.target_key)}):
        d = decisions.effective(rows, k, asset_id)
        if d is not None and d.status == "rejected" and d.keep_stopped:
            out.append(k)
    return out


def message(token_hash: str, asset_id: int, kind: str, value: str) -> bytes:
    return "|".join(["caiva-br-block-v1", token_hash, str(asset_id), kind, value]).encode()


def wanted_for_agent(db: Session, agent) -> Optional[List[Dict[str, Any]]]:
    """The job poll's "br_block" (1.5.4+), or None (field left out: the agent changes nothing). Never [] on an
    error: [] tells the agent to remove everything CAIVA added."""
    from grc.modules.ai_inventory.pc_block import _version_tuple
    from . import actions
    if not agent.asset_id or _version_tuple(agent.agent_version) < actions.ACTION_MIN or not agent.api_token_hash:
        return None
    if signing.private_key() is None:
        return None
    out = []
    for k in wanted_keys(db, agent.tenant_id, agent.asset_id):
        kind, v = KIND[type_of(k)], value_of(k)
        out.append({"kind": kind, "value": v, "asset_id": agent.asset_id,
                    "sig": signing.sign(message(agent.api_token_hash, agent.asset_id, kind, v))})
    return out


_STATES = ("blocked", "unblocked", "failed", "not_supported", "not_found", "needs_admin")


def store_results(db: Session, tenant_id: int, asset_id: int, results: Iterable[Dict[str, Any]], via: str,
                  agent_id: Optional[int] = None) -> int:
    """Per site / extension and PC: what the browsers' policy now says. Rows for values no longer on the PC's list
    become "unblocked" (the agent / script removed them). The caller commits."""
    wanted = set(wanted_keys(db, tenant_id, asset_id))
    now = datetime.utcnow()
    seen = set()
    n = 0
    for raw in list(results)[:500]:
        if not isinstance(raw, dict) or raw.get("state") not in _STATES:
            continue
        kind, v = str(raw.get("kind") or ""), str(raw.get("value") or "").lower()
        key = ("ext:" if kind == "extension" else "web:" if kind == "domain" else "") + v
        if key not in wanted:
            continue
        seen.add(key)
        _upsert(db, tenant_id, asset_id, key, raw["state"], str(raw.get("detail") or "").strip()[:500] or None,
                via, agent_id, now)
        n += 1
    for b in db.query(SoftwareBlock).filter(SoftwareBlock.tenant_id == tenant_id, SoftwareBlock.asset_id == asset_id,
                                            SoftwareBlock.state != "unblocked").all():
        if is_browser_key(b.target_key) and b.target_key not in wanted:
            b.state, b.detail, b.updated_at = "unblocked", "Removed from the browsers' policy.", now
    db.flush()
    return n


def _upsert(db, tenant_id, asset_id, key, state, detail, via, agent_id, now) -> None:
    b = (db.query(SoftwareBlock).filter(SoftwareBlock.tenant_id == tenant_id, SoftwareBlock.asset_id == asset_id,
                                        SoftwareBlock.target_key == key).first())
    if b is None:
        b = SoftwareBlock(tenant_id=tenant_id, asset_id=asset_id, target_key=key)
        db.add(b)
    b.state, b.detail, b.via, b.agent_id, b.updated_at = state, detail, via, agent_id, now


def record_agent_results(db: Session, agent, results: Iterable[Dict[str, Any]]) -> int:
    if not agent.asset_id:
        return 0
    n = store_results(db, agent.tenant_id, agent.asset_id, results, "agent", agent.id)
    db.commit()
    return n


# ─── agentless: one signed action per PC with its whole list ─────────────────

def agentless_target(db: Session, tenant_id: int, asset_id: int) -> str:
    vals = [{"kind": KIND[type_of(k)], "value": value_of(k)} for k in wanted_keys(db, tenant_id, asset_id)]
    return json.dumps({"type": "browser", "values": vals}, sort_keys=True, separators=(",", ":"))


def sync_agentless(db: Session, tenant_id: int, asset_id: Optional[int] = None,
                   user_id: Optional[int] = None) -> List[int]:
    """Queue the browser list for every agentless PC that has (or had) a browser decision. Commits and submits."""
    from . import agentless, decisions
    from .models import SoftwareAction
    rows = decisions._rows(db, tenant_id)
    if not any(is_browser_key(r.target_key) for r in rows) or signing.private_key() is None:
        return []
    had = {a for (a,) in db.query(SoftwareBlock.asset_id).filter(
        SoftwareBlock.tenant_id == tenant_id, SoftwareBlock.via == "agentless",
        SoftwareBlock.target_key.like("ext:%") | SoftwareBlock.target_key.like("web:%")).all()}
    queued = []
    for h in pcs(db, tenant_id, [asset_id] if asset_id is not None else None):
        if not wanted_keys(db, tenant_id, h.id, rows) and h.id not in had:
            continue
        via, transport, _p, _why = agentless.method(db, h)
        if via != "agentless" or transport not in ("windows", "linux"):
            continue
        waiting = db.query(SoftwareAction).filter(SoftwareAction.tenant_id == tenant_id, SoftwareAction.asset_id == h.id,
                                                  SoftwareAction.target_key == POLICY_KEY,
                                                  SoftwareAction.state == "queued").first()
        if waiting is not None:   # not run yet: it takes the list as it is now
            waiting.target = agentless_target(db, tenant_id, h.id)
            agentless.sign_row(waiting)
            queued.append(waiting.id)
            continue
        now = datetime.utcnow()
        row = SoftwareAction(tenant_id=tenant_id, asset_id=h.id, target_type="browser", target_key=POLICY_KEY,
                             target_name="Browser policy", target=agentless_target(db, tenant_id, h.id),
                             kind="browser", via="agentless", state="queued", requested_by=user_id, requested_at=now,
                             expires_at=now + agentless.EXPIRES)
        db.add(row)
        db.flush()
        agentless.sign_row(row)
        queued.append(row.id)
    db.commit()
    agentless.submit(db, queued)
    return queued
