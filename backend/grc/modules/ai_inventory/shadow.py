"""Shadow AI (read only): every AI use in the estate that IT has not approved.

Shadow = the tool is unreviewed (IT does not know it yet), or it is rejected and was still seen after the rejection
(a rule broken). Approved and approved-with-conditions tools are left out. The decision is the one approval list
(approval.py), so app, website, extension, key and network use of one tool share one Approve / Reject.

One row per (tool, where seen, PC, person). Where seen:
  desktop_app   a program on the PC: the AI register's host items (agent / agentless / probe / installed software)
                and network-watch traffic of a program that is not a browser;
  browser_site  network-watch traffic of a browser (site + active minutes only: no URL, title or content), and
                visits from the browser's own history (browser_history.py: site + day + visit count);
  browser_ext   an AI browser extension from the host's browser read (name, browser, profile user);
  api_key       an AI provider key found on the PC (ai_keys: never the key);
  connector     what the bank's network tells: NetFlow, proxy logs (Zscaler / Netskope / Squid), identity grants.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import String, cast, text
from sqlalchemy.orm import Session

from . import websites
from .approval import approval_for, approval_map
from .catalogue import entry, match_browser_extension
from .findings import TOOL_CATEGORIES

logger = logging.getLogger(__name__)
WHERE = ("desktop_app", "browser_site", "browser_ext", "api_key", "connector")
_HOST_SOURCES = {"agent", "agentless", "probe", "inventory", "otel"}   # a program on the PC (not netflow / identity / cloud)
SETTING = "ai_shadow_sensitive_departments"
NEW_DAYS = 7
MAX_ROWS = 5000
Key = Tuple[str, str, Optional[int], str]   # (tool, where, host id, user lower-case)
# Service accounts are not people: the row stays, but it counts no person (SYSTEM, LOCAL/NETWORK SERVICE,
# machine accounts "PC$", Linux daemon users such as systemd-coredump, or "systemd+" as ps cuts it, a bare uid),
# and a tool's own daemon user (the Ollama installer runs it as "ollama").
_SERVICE_USER = re.compile(r"^(s-1-5-(18|19|20)|nt authority\\.*|system|local service|network service|.*\$|systemd[-+].*|\d+)$", re.I)


def _iso(v: Any) -> Optional[str]:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day).isoformat()
    return v or None


class _Rows:
    """Rows merged by Key: first / last widen, counts add up, `via` collects how it was seen; days feed the trend."""

    def __init__(self) -> None:
        self.by: Dict[Key, Dict[str, Any]] = {}

    def add(self, key: str, where: str, host_id: Optional[int], user: Optional[str], first: Any, last: Any,
            via: str, count: int = 0, days: Iterable[date] = (), account: Optional[str] = None,
            visits: int = 0, day_only: bool = False, target: Optional[str] = None) -> None:
        if not key or entry(key) is None or entry(key)["category"] not in TOOL_CATEGORIES:
            return
        u = (user or "").strip()
        if _SERVICE_USER.match(u) or u.lower() == key:
            u = ""
        r = self.by.setdefault((key, where, host_id, u.lower()), {
            "key": key, "where": where, "host_id": host_id, "user": u or None, "first_seen": None, "last_seen": None,
            "count": 0, "visits": 0, "via": [], "days": set(), "account": None, "day_only": True,
            "targets": set()})
        f, l = _iso(first), _iso(last)
        r["first_seen"] = min(x for x in (r["first_seen"], f) if x) if (r["first_seen"] or f) else None
        r["last_seen"] = max(x for x in (r["last_seen"], l) if x) if (r["last_seen"] or l) else None
        r["count"] += int(count or 0)
        r["visits"] += int(visits or 0)
        r["day_only"] = r["day_only"] and day_only     # times known to the day only (history): judged per day
        if via and via not in r["via"]:
            r["via"].append(via)
        r["days"].update(days)
        if target:
            r["targets"].add(target.lower())
        r["account"] = account or r["account"]


# ─── sources ─────────────────────────────────────────────────────────────────

def _host_items(rows: _Rows, hosts: list) -> None:
    """AI register items: programs on PCs, and NetFlow sightings (bank network, per device, no person)."""
    for h in hosts:
        for it in (h.platform_properties or {}).get("ai_items") or []:
            if not isinstance(it, dict) or it.get("status") == "removed" or it.get("category") == "browser_extension":
                continue
            for src, s in (it.get("sources") or {}).items():
                if src == "netflow":
                    rows.add(it.get("key"), "connector", h.id, None, s.get("first_seen"), s.get("last_seen"), "NetFlow")
                elif src in _HOST_SOURCES:
                    for u in s.get("users") or [None]:
                        rows.add(it.get("key"), "desktop_app", h.id, u, s.get("first_seen"), s.get("last_seen"),
                                 {"inventory": "installed software"}.get(src, src))


MAX_TARGETS = 20


def _targets(r: Dict[str, Any]) -> list:
    """What the browsers can block for a row: the exact sites seen (history) or else the tool's own web domains
    (the network watch names only the service); an extension's id. Empty for apps, keys and connectors."""
    if r["where"] == "browser_site":
        return sorted(r["targets"] or set(websites.domains(r["key"])))[:MAX_TARGETS]
    return sorted(r["targets"])[:MAX_TARGETS] if r["where"] == "browser_ext" else []


def _net_usage(db: Session, tenant_id: int, rows: _Rows, since: date) -> None:
    """Network watch: browser traffic = website, any other program = desktop app. Programs on the CAIVA server are
    left out (its own and the gateway's upstream AI calls); a browser on it still counts."""
    from grc.ai_gateway.customer.bypass import BROWSERS, _program, server_hosts
    from grc.modules.ai_observability.models import AiObsNetUsage as N
    skip = server_hosts(db, tenant_id)
    for r in db.query(N).filter(N.tenant_id == tenant_id, N.day >= since).yield_per(1000):
        prog = _program(r.process)
        where = "browser_site" if prog in BROWSERS else "desktop_app"
        if r.host_asset_id in skip and where != "browser_site":
            continue
        rows.add(websites.key_for_net(r.service), where, r.host_asset_id, r.user_name, r.first_seen, r.last_seen,
                 prog or r.origin, r.minutes, [r.day])


def _browser_history(db: Session, tenant_id: int, rows: _Rows, since: date) -> None:
    """Visits to AI sites from the PCs' browser histories (agent >= 1.5.4 or the agentless scan). Day-level times:
    a first read brings back up to 90 days at once, so the receive time says nothing about when the visit was."""
    from .browser_history import BROWSERS
    from .models import AiBrowserVisit as V
    for r in db.query(V).filter(V.tenant_id == tenant_id, V.day >= since).yield_per(1000):
        rows.add(r.catalogue_key, "browser_site", r.host_asset_id, r.user_name, r.day, r.day,
                 f"{BROWSERS.get(r.browser, (r.browser,))[0]} history", days=[r.day], visits=r.visits, day_only=True,
                 target=r.site)


def _extensions(rows: _Rows, assets: list) -> None:
    """AI browser extensions per browser and profile user (software_facts[<browser>].properties.extensions)."""
    for a in assets:
        facts = (a.platform_properties or {}).get("software_facts")
        for browser, fact in (facts.items() if isinstance(facts, dict) else []):
            props = fact.get("properties") if isinstance(fact, dict) else None
            data = ((props or {}).get("extensions") or {}).get("data") if isinstance(props, dict) else None
            for ext in data if isinstance(data, list) else []:
                name = ext.get("name") if isinstance(ext, dict) else None
                key = websites.key_for_extension(name) or match_browser_extension(name)
                if key:
                    rows.add(key, "browser_ext", a.id, ext.get("user"), fact.get("read_at"), fact.get("read_at"),
                             f"{fact.get('product') or browser}: {name}", target=ext.get("id"))


def _keys(db: Session, tenant_id: int, rows: _Rows) -> None:
    """AI provider keys on PCs that are still there (never the key; kind + app only, not the file path)."""
    from grc.modules.ai_keys.models import AiKeySighting as K
    for k in db.query(K).filter(K.tenant_id == tenant_id, K.gone_at.is_(None)):
        rows.add(websites.key_for_provider(k.provider), "api_key", k.host_asset_id, k.os_user, k.first_seen,
                 k.last_seen, f"{k.provider} key in {k.app or ('a file' if k.kind == 'file' else 'a variable')} (…{k.hint or ''})")


def _connectors(db: Session, tenant_id: int, rows: _Rows, since: date, people: bool = True) -> None:
    """Proxy logs and identity grants (people as pseudonyms unless the tenant opted in to names; none at all when
    the viewer may not see the per-person list, people=False)."""
    from .models import AiSaasUsage as S
    for r in db.query(S).filter(S.tenant_id == tenant_id, S.day >= since):
        ev = r.evidence or {}
        company = r.source.startswith("identity:")
        assets = [] if company else ev.get("assets") or []   # an identity row's asset is the connector, not a PC
        host = assets[0] if len(assets) == 1 else None
        user = "everyone (admin grant)" if r.user_ref == "*" else r.user_ref if people else None
        rows.add(r.catalogue_key, "connector", host, user, r.day, r.day, r.source,
                 int(ev.get("requests") or 0), [r.day], "company" if company else None)


MAX_UNKNOWN_DEVICES = 10      # addresses listed on a tool's "not in the inventory" NetFlow row


def _netflow_unknown(db: Session, tenant_id: int, rows: _Rows, days: int, resolver=None) -> None:
    """NetFlow traffic to an AI service from an address that is not in the inventory (an unmanaged device). Devices
    in the inventory come with their AI items above. Ported from the ai-gov-gaps branch's Shadow AI (_netflow)."""
    from grc.models import NetFlowSeen
    from grc.modules.netflow.ai_dest import ai_traffic
    since = datetime.utcnow() - timedelta(days=days)
    try:
        with db.begin_nested():
            if db.query(NetFlowSeen.id).filter(NetFlowSeen.tenant_id == tenant_id, NetFlowSeen.last_seen >= since).first() is None:
                return                                    # no flow data: skip resolving the AI domains
            traffic = ai_traffic(db, [tenant_id], days * 24, resolver=resolver)
    except Exception:  # noqa: BLE001 - flow data missing or unreadable: the other sources still show
        logger.warning("Shadow AI: NetFlow AI traffic not read", exc_info=True)
        return
    listed: Dict[str, int] = {}
    for t in traffic:
        if t.get("asset"):
            continue
        n = listed.get(t["key"], 0)
        listed[t["key"]] = n + 1
        rows.add(t["key"], "connector", None, None, t.get("first_seen"), t.get("last_seen"),
                 f"NetFlow: {t['src_ip']} (not in the inventory)" if n < MAX_UNKNOWN_DEVICES else "NetFlow: more devices not in the inventory")


def setup(db: Session, tenant_id: int) -> Dict[str, Any]:
    """Which Shadow AI sources are set up, for the page's "what CAIVA looks at" line. A source whose data is still
    kept counts as set up, so the page never says "not connected" next to its own rows. NetFlow, proxy and
    identity ported from the ai-gov-gaps branch's Shadow AI (setup); network watch and browser history added."""
    from grc.models import NetFlowSeen
    from grc.modules.ai_observability.models import AiObsNetUsage
    from .models import AiBrowserVisit, AiSaasUsage
    week = datetime.utcnow() - timedelta(days=7)

    def has(q) -> bool:
        try:
            with db.begin_nested():
                return q.first() is not None
        except Exception:  # noqa: BLE001 - a source's table missing: not set up
            return False

    def kept(kind: str) -> bool:
        return has(db.query(AiSaasUsage.id).filter(AiSaasUsage.tenant_id == tenant_id, AiSaasUsage.source.like(f"{kind}:%")))
    try:
        from grc.modules.netmon.alarms import settings as netmon_settings
        from .saas_usage import identity_connectors
        with db.begin_nested():
            proxies = netmon_settings(db, tenant_id).get("proxy_sources") or []
            connectors = len(identity_connectors(db, tenant_id))
    except Exception:  # noqa: BLE001 - network monitoring or connectors not set up in this database
        proxies, connectors = [], 0
    return {"network_watch": has(db.query(AiObsNetUsage.id).filter(AiObsNetUsage.tenant_id == tenant_id)),
            "browser_history": has(db.query(AiBrowserVisit.id).filter(AiBrowserVisit.tenant_id == tenant_id)),
            "netflow": has(db.query(NetFlowSeen.id).filter(NetFlowSeen.tenant_id == tenant_id, NetFlowSeen.last_seen >= week)),
            "proxy": bool(proxies) or kept("proxy"), "proxy_sources": len(proxies),
            "identity": bool(connectors) or kept("identity"), "identity_connectors": connectors}


# ─── decision, risk, gate ────────────────────────────────────────────────────

def _sensitive(db: Session, tenant_id: int) -> set:
    from grc.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return {str(d).strip().lower() for d in ((t.settings or {}).get(SETTING) or []) if str(d).strip()} if t else set()


def _risk(site_risk: Optional[str], broken: bool, sensitive: bool, row: Dict[str, Any]) -> Tuple[str, List[str]]:
    why = []
    if broken:
        why.append("rejected tool still used")
    if site_risk == "high":
        why.append("high-risk AI service")
    if sensitive:
        why.append("sensitive department")
    if row["where"] == "api_key":
        why.append("direct API access")
    if row["account"] != "company":
        why.append("personal or unknown account")
    level = ("high" if broken or site_risk == "high" or (sensitive and site_risk != "low")
             else "medium" if site_risk == "medium" or sensitive or row["where"] == "api_key" else "low")
    return level, why


def _gates(db: Session, tenant_id: int, keys: set, rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Per tool: PCs where the agent blocks it, browser blocking (not available yet), whether its provider is
    behind the CAIVA AI gateway, and whether it is only seen by the bank's network (CAIVA sees, cannot block)."""
    from grc.ai_gateway.customer.bypass import services
    from .models import AiPcBlock
    blocked: Dict[str, int] = {}
    for (k,) in db.query(AiPcBlock.catalogue_key).filter(AiPcBlock.tenant_id == tenant_id, AiPcBlock.state == "blocked",
                                                          AiPcBlock.catalogue_key.in_(keys or {""})):
        blocked[k] = blocked.get(k, 0) + 1
    gw = {websites.key_for_net(s) for s in services(db, tenant_id)}
    out = {}
    for k in keys:
        mine = {r["where"] for r in rows if r["key"] == k}
        out[k] = {"pc_blocked": blocked.get(k, 0), "browser_blocked": None, "gateway": k in gw,
                  "network_only": mine == {"connector"}}
    return out


# a PC's browser-block result (software enforcement, grc_software_blocks), the most telling first
BLOCK_STATES = ("blocked", "needs_admin", "failed", "not_supported", "not_found", "unblocked")
_BLOCK_PREFIX = {"browser_site": "web:", "browser_ext": "ext:"}


def _browser_blocks(db: Session, tenant_id: int) -> Dict[Tuple[int, str], Dict[str, Any]]:
    """(PC, "web:<host>" | "ext:<id>") -> {state, detail}: what blocking a site or extension in the browsers did on
    each PC. Empty where software enforcement is not installed (its table is read, never required)."""
    try:
        with db.begin_nested():
            got = db.execute(text("SELECT asset_id, target_key, state, detail FROM grc_software_blocks "
                                  "WHERE tenant_id = :t AND (target_key LIKE 'web:%' OR target_key LIKE 'ext:%')"),
                             {"t": tenant_id}).fetchall()
    except Exception:  # noqa: BLE001 - no enforcement table: no block results
        return {}
    return {(a, k): {"state": st, "detail": d} for a, k, st, d in got if st in BLOCK_STATES}


def _row_block(r: Dict[str, Any], targets: list, blocks: Dict[Tuple[int, str], Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """This row's PC's block result for its sites / extension ids (the most telling one), or None."""
    pre = _BLOCK_PREFIX.get(r["where"])
    got = [blocks[(r["host_id"], pre + t)] for t in targets if pre and r["host_id"] and (r["host_id"], pre + t) in blocks]
    return min(got, key=lambda b: BLOCK_STATES.index(b["state"])) if got else None


def _tool_blocks(tools: List[Dict[str, Any]], rows: List[Dict[str, Any]],
                 blocks: Dict[Tuple[int, str], Dict[str, Any]]) -> None:
    """Per tool: PCs per block state, over its sites (seen or its own domains) and extension ids, on every PC."""
    for t in tools:
        keys = {"web:" + d for d in websites.domains(t["key"])}
        keys |= {_BLOCK_PREFIX[r["where"]] + x for r in rows if r["key"] == t["key"] and r["where"] in _BLOCK_PREFIX
                 for x in r["targets"]}
        per_pc: Dict[int, str] = {}
        for (pc, k), b in blocks.items():
            if k in keys and (pc not in per_pc or BLOCK_STATES.index(b["state"]) < BLOCK_STATES.index(per_pc[pc])):
                per_pc[pc] = b["state"]
        t["blocks"] = {st: n for st in BLOCK_STATES if (n := sum(v == st for v in per_pc.values()))}


def _decide(db: Session, tenant_id: int, raw: List[Dict[str, Any]], hosts: Dict[int, Any],
            blocks: Optional[Dict[Tuple[int, str], Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Keep the shadow rows (unreviewed, or rejected and seen after the rejection) with tool, PC, decision and risk.
    A rejected website / extension row not used since stays while its PC has a browser-block result ("rejected"), so
    the block can be seen and lifted from it."""
    amap = approval_map(db, tenant_id)
    blocks = blocks or {}
    sensitive = _sensitive(db, tenant_id)
    out = []
    for r in raw:
        a = approval_for(db, tenant_id, r["key"], r["host_id"], amap)
        # connector and browser-history rows only know the day: use on the day of the rejection counts as after it
        seen, when = ((r["last_seen"] or "")[:10] + "~", (a["decided_at"] or "")[:10]) \
            if r["where"] == "connector" or r["day_only"] else (r["last_seen"], a["decided_at"] or "")
        broken = a["status"] == "rejected" and bool(r["last_seen"]) and seen > when
        targets = _targets(r)
        block = _row_block(r, targets, blocks)
        if a["status"] != "unreviewed" and not broken and not (a["status"] == "rejected" and block):
            continue
        e, site = entry(r["key"]), websites.site(r["key"]) or {}
        h = hosts.get(r["host_id"])
        dept = (h.department or None) if h is not None else None
        level, why = _risk(site.get("risk"), broken, bool(dept and dept.strip().lower() in sensitive), r)
        out.append({**{k: v for k, v in r.items() if k not in ("days", "day_only", "targets")}, "targets": targets, "block": block, "name": site.get("label") or e["name"], "provider": e["provider"],
                    "category": site.get("category") or e["category"], "site_risk": site.get("risk"),
                    "host_name": (h.host_name or h.name or h.ip_address) if h is not None else None,
                    "department": dept,
                    "status": "rule_broken" if broken else "rejected" if a["status"] == "rejected" else "unreviewed",
                    "approval": {"status": a["status"], "reason": a["conditions"] if a["status"] == "rejected" else None,
                                 "decided_at": a["decided_at"]},
                    "risk": level, "risk_reasons": why})
    return out


def _trend(raw: List[Dict[str, Any]], kept: set, since: date, today: date) -> List[Dict[str, Any]]:
    """Per day: shadow uses seen that day (rows with daily data: network watch and connectors), by where seen."""
    days = {since + timedelta(d): {w: 0 for w in WHERE} for d in range((today - since).days + 1)}
    for r in raw:
        if (r["key"], r["where"], r["host_id"], (r["user"] or "").lower()) in kept:
            for d in r["days"]:
                if d in days:
                    days[d][r["where"]] += 1
    return [{"day": d.isoformat(), **v, "total": sum(v.values())} for d, v in sorted(days.items())]


def _tools(rows: List[Dict[str, Any]], gates: Dict[str, Dict[str, Any]], new_since: str) -> List[Dict[str, Any]]:
    by: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        t = by.setdefault(r["key"], {"key": r["key"], "name": r["name"], "catalogue_name": (entry(r["key"]) or {}).get("name"),
                                     "provider": r["provider"],
                                     "category": r["category"], "site_risk": r["site_risk"], "status": "unreviewed",
                                     "approval": r["approval"], "where": set(), "people": set(), "pcs": set(),
                                     "first_seen": r["first_seen"], "last_seen": r["last_seen"], "uses": 0,
                                     "risk": "low", "gate": gates.get(r["key"])})
        t["where"].add(r["where"])
        if r["user"]:
            t["people"].add(r["user"].lower())
        if r["host_id"]:
            t["pcs"].add(r["host_id"])
        t["first_seen"] = min(x for x in (t["first_seen"], r["first_seen"]) if x) if (t["first_seen"] or r["first_seen"]) else None
        t["last_seen"] = max(x for x in (t["last_seen"], r["last_seen"]) if x) if (t["last_seen"] or r["last_seen"]) else None
        t["uses"] += 1
        t["status"] = min(t["status"], r["status"], key=("rule_broken", "rejected", "unreviewed").index)
        t["risk"] = max(t["risk"], r["risk"], key=("low", "medium", "high").index)
    return sorted(({**t, "where": sorted(t["where"], key=WHERE.index), "people": len(t["people"]), "pcs": len(t["pcs"]),
                    "new": bool(t["first_seen"] and t["first_seen"] >= new_since)} for t in by.values()),
                  key=lambda t: (t["status"] != "rule_broken", ("high", "medium", "low").index(t["risk"]), -t["uses"]))


def shadow_view(db: Session, tenant_id: int, days: int = 30, now: Optional[datetime] = None,
                connector_people: bool = True) -> Dict[str, Any]:
    """The Shadow AI view: rows, one per tool / where seen / PC / person; tools; trend; counts."""
    from grc.models import ITAsset
    now = now or datetime.utcnow()
    since = (now - timedelta(days=days - 1)).date()
    rows = _Rows()
    ai_hosts = [h for h in _assets(db, tenant_id, '"ai_items"') if (h.platform_properties or {}).get("ai_items")]
    _host_items(rows, ai_hosts)
    _net_usage(db, tenant_id, rows, since)
    _browser_history(db, tenant_id, rows, since)
    _extensions(rows, _assets(db, tenant_id, '"extensions"'))
    _keys(db, tenant_id, rows)
    _connectors(db, tenant_id, rows, since, connector_people)
    _netflow_unknown(db, tenant_id, rows, days)
    raw = [r for r in rows.by.values() if not r["last_seen"] or r["last_seen"] >= since.isoformat()]
    ids = {r["host_id"] for r in raw if r["host_id"]}
    hosts = {a.id: a for a in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id.in_(ids or {-1}))}
    raw = [r for r in raw if not r["host_id"] or r["host_id"] in hosts]   # a deleted PC's leftovers are not shown
    blocks = _browser_blocks(db, tenant_id)
    kept = sorted(_decide(db, tenant_id, raw, hosts, blocks), key=lambda r: r["last_seen"] or "", reverse=True)
    keyset = {(r["key"], r["where"], r["host_id"], (r["user"] or "").lower()) for r in kept}
    tools = _tools(kept, _gates(db, tenant_id, {r["key"] for r in kept}, kept), (now - timedelta(days=NEW_DAYS)).isoformat())
    with_sessions = _with_sessions(db, tenant_id, {t["key"] for t in tools})
    _tool_blocks(tools, kept, blocks)
    for t in tools:
        t["sessions"] = t["key"] in with_sessions
    return {"days": days, "generated_at": now.isoformat(), "truncated": len(kept) > MAX_ROWS, "rows": kept[:MAX_ROWS],
            "tools": tools, "trend": _trend(raw, keyset, since, now.date()),
            "counts": {"tools": len(tools), "rule_broken": sum(t["status"] == "rule_broken" for t in tools),
                       "new_this_week": sum(t["new"] for t in tools), "high_risk": sum(t["risk"] == "high" for t in tools),
                       "people": len({r["user"].lower() for r in kept if r["user"]}),
                       "pcs": len({r["host_id"] for r in kept if r["host_id"]}),
                       "by_where": {w: sum(r["where"] == w for r in kept) for w in WHERE}},
            "sensitive_departments": sorted(_sensitive(db, tenant_id)), "setup": setup(db, tenant_id)}


def _with_sessions(db: Session, tenant_id: int, keys: set) -> set:
    """Tools AI Observability has sessions for (a source carries the tool's catalogue key): the row links there."""
    from grc.modules.ai_observability.models import AiObsSource as S
    if not keys:
        return set()
    return {k for (k,) in db.query(S.catalogue_key).filter(S.tenant_id == tenant_id, S.catalogue_key.in_(keys)).distinct()}


def _assets(db: Session, tenant_id: int, marker: str) -> list:
    """Assets whose properties JSON mentions marker (text pre-filter, as hosts_with_ai does)."""
    from grc.models import ITAsset
    return db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                    cast(ITAsset.platform_properties, String).like(f"%{marker}%")).all()
