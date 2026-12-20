"""AI inventory ingest (F5), scoring (F9) and the approval refresh (F7).

One entry for every collector: ingest_ai_items(db, host_asset, items, source, gpu=...).
AI items live ON THE HOST (plan §8.8): platform_properties["ai_items"] = one dict per catalogue key (with its users), plus the
host roll-up in ["ai_rollup"]. Matching detected_software_json entries get ai_key / ai_category (AI badge in
the Software list). An item the operator already tracked as a child asset ("Track as asset") also gets the
child's platform_properties["ai"]. No child asset is ever created here.

Privacy: payloads are allow-listed field by field. Never stored: file contents, prompts, evidence strings,
MCP env / args values, user paths (model names from a file scan keep only the file name).
"""
from __future__ import annotations

import copy
import hashlib
import logging
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import String, cast
from sqlalchemy.orm import Session

from .catalogue import CATEGORIES, entry, exposed_listens, match_browser_extension, match_software, mcp_is_shell

logger = logging.getLogger(__name__)

SOURCES = ("agent", "agentless", "probe", "netflow", "identity", "repo", "cloud", "otel")   # otel: AI Observability telemetry
DERIVED = "inventory"            # items read off the host's installed-software list
MAX_ITEMS = 200                  # per host
MAX_USERS = 50                   # user names kept per item
MISSES_TO_DROP = 3               # full collections in a row a source may miss an item before it stops counting
_MAX_LISTEN, _MAX_MODELS, _MAX_MCP, _MAX_GPU = 32, 100, 50, 8
FACTOR_WEIGHTS = {"exposure": 23, "approval": 18, "mcp_capability": 13, "model_source": 9, "secrets_exposure": 13,
                  "assessment": 14, "evaluation": 10}  # sums to 100; equal to risk_posture CATALOG["ai"]
# The CISO-approved AI criticality assessment's band (criticality.py) -> the item's "assessment" factor
ASSESSMENT_SCORE = {"mission_critical": 1.0, "high": 0.75, "moderate": 0.5, "low": 0.25}
# The latest LLM evaluation of each model on the item (ai_evaluations): a failed gate on bias / toxicity is high
EVALUATION_SCORE = {"high": 1.0, "medium": 0.6}
MAX_EVALUATIONS = 50   # models per item
APPROVAL_SCORE = {"approved": 0.0, "approved_with_conditions": 0.0, "unreviewed": 0.6, "rejected": 1.0}
# Local runtimes that serve their API with no authentication by default: exposed = anyone can use / pull / delete.
_NO_AUTH = {"ollama", "lmstudio", "localai", "llama-cpp", "vllm", "text-generation-webui", "comfyui", "gpt4all", "jan"}
_CHANGE_SOURCE = {"agent": "agent", "agentless": "scan", "probe": "discovery", "netflow": "connector",
                  "identity": "connector", "repo": "scan", "cloud": "connector", "otel": "connector"}


# ─── tenant switch + workflow hook point ─────────────────────────────────────

def ai_discovery_enabled(db: Session, tenant_id: Optional[int]) -> bool:
    """Tenant setting ai_discovery_enabled (Tenant.settings), default on. Unreadable -> on."""
    try:
        from grc.models import Tenant
        t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
        return ((t.settings or {}) if t else {}).get("ai_discovery_enabled", True) is not False
    except Exception:  # noqa: BLE001 - older schema / no row: default on
        return True


def _dedupe(key: str) -> str:
    """wf_events.dedupe_key is String(200): long keys (a long model name) keep a prefix + digest."""
    return key if len(key) <= 200 else f"{key[:150]}#{hashlib.sha1(key.encode('utf-8', 'replace')).hexdigest()}"


def _emit(db: Session, tenant_id: Optional[int], events: List[Tuple[str, Dict[str, Any], str]]) -> int:
    """Record workflow events (name, payload, dedupe key) in the wf_events outbox. workflows.hooks.emit only
    adds rows (the caller owns the commit), so this never commits; it runs in a SAVEPOINT so a failure (table
    missing, ...) never poisons the caller's transaction. No-op without the workflows module. Returns recorded."""
    if not events:
        return 0
    try:
        from grc.modules.workflows.hooks import emit
    except Exception:  # noqa: BLE001
        return 0
    try:
        with db.begin_nested():
            return sum(bool(emit(db, tenant_id, n, p, dedupe_key=_dedupe(k))) for n, p, k in events)
    except Exception:  # noqa: BLE001 - an event must never fail an ingest
        logger.warning("ai_inventory: events %s not recorded", [e[0] for e in events], exc_info=True)
        return 0


def _port(it: Dict[str, Any]) -> Optional[int]:
    open_ = exposed_listens(it["key"], it.get("listen")) or it.get("listen") or []
    return open_[0].get("port") if open_ else None


def _events(host, before: Dict[str, Dict[str, Any]], items: List[Dict[str, Any]]) -> list:
    """ai.tool_detected (first sighting on the host), ai.runtime_exposed (exposed false -> true, once per
    exposure episode), ai.model_added (a model name not on the item before). Names and facts only."""
    out = []
    host_name = host.host_name or host.name or host.ip_address
    for it in items:
        if it.get("status") == "removed":
            continue
        key, prev = it["key"], before.get(it["key"])
        p = {"host_asset_id": host.id, "host_name": host_name, "key": key, "name": it.get("name"),
             "category": it.get("category"), "version": it.get("version"), "exposed": bool(it.get("exposed")),
             "port": _port(it), "users": list(it.get("users") or [])}
        if prev is None:
            out.append(("ai.tool_detected", p, f"{host.id}:{key}"))
        if it.get("exposed") and not (prev or {}).get("exposed"):
            out.append(("ai.runtime_exposed", p, f"{host.id}:{key}:exposed:{it.get('first_exposed_at')}"))
        if prev is None:  # models present at first sighting are part of ai.tool_detected, not "added"
            continue
        for m in sorted({m["name"] for m in it.get("models") or [] if m.get("name")} - prev["models"]):
            out.append(("ai.model_added", {**p, "model": m}, f"{host.id}:{key}:{m}"))
    return out


# ─── payload allow-list ──────────────────────────────────────────────────────

def _s(v: Any, n: int) -> Optional[str]:
    if v is None or isinstance(v, (dict, list)):
        return None
    t = " ".join(str(v).split())[:n]
    return t or None


def _int(v: Any, lo: int, hi: int) -> Optional[int]:
    if isinstance(v, bool):
        return None
    try:
        i = int(v)
    except (TypeError, ValueError):
        return None
    return i if lo <= i <= hi else None


_ABS_PATH = re.compile(r"^([a-z]:[\\/]|[\\/]|~)", re.I)


def _no_path(name: Optional[str]) -> Optional[str]:
    """A file-system path loses its directories (they can carry user names); registry names like
    hf.co/org/model:tag are not paths and are kept."""
    if not name:
        return None
    if _ABS_PATH.match(name) or "\\" in name:
        return re.split(r"[\\/]", name.rstrip("\\/"))[-1] or None
    return name


def _clean_listen(v: Any, source: str) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for l in v if isinstance(v, list) else []:
        if not isinstance(l, dict):
            continue
        port = _int(l.get("port"), 1, 65535)
        if port is None:
            continue
        bind = _s(l.get("bind"), 64) or ("network" if source == "probe" else None)  # the probe reached it over the network
        if (port, bind) not in seen:
            seen.add((port, bind))
            out.append({"port": port, "bind": bind})
    return out[:_MAX_LISTEN]


def _clean_models(v: Any) -> List[Dict[str, Any]]:
    # one row per model name: /api/tags and /v1/models report the same model, only one with a size
    by_name: Dict[str, Dict[str, Any]] = {}
    for m in v if isinstance(v, list) else []:
        if not isinstance(m, dict):
            continue
        name = _no_path(_s(m.get("name"), 200))
        if not name:
            continue
        row = {"name": name, "size_bytes": _int(m.get("size_bytes"), 0, 10 ** 15),
               "root_label": _no_path(_s(m.get("root_label"), 64))}
        prev = by_name.get(name)
        by_name[name] = row if prev is None else {
            "name": name, "size_bytes": prev["size_bytes"] if prev["size_bytes"] is not None else row["size_bytes"],
            "root_label": prev["root_label"] or row["root_label"]}
    return list(by_name.values())[:_MAX_MODELS]


_PKG = re.compile(r"^@?[\w.-]+(/[\w.-]+)?(@[\w.^~=<>-]+)?$")
# same rules as the Go agent (agent/collectors/ai_parse.go MCPCommand): never keep the value of a flag,
# a token-shaped argument, or a shell's command line as the "package"
_SECRET_FLAG = re.compile(r"^-.*(key|token|secret|passw|pwd|auth|cred|bearer)", re.I)
_SECRET_TOK = re.compile(r"^(sk-|sk_|pk_|rk_|ghp_|gho_|ghu_|ghs_|github_pat_|glpat-|xox[abprs]-|AKIA|ASIA|hf_|AIza|ya29\.|eyJ)")
_SHELLS = {"bash", "sh", "zsh", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe"}
_BOOL_FLAGS = {"-y", "--yes", "-q", "--quiet", "--silent", "-i", "-t", "-it", "--rm", "--no-install", "--offline",
               "--refresh", "--isolated"}


def _mcp_command(command: Any, args: Any) -> Optional[str]:
    """Executable name + the package it launches (e.g. "npx @modelcontextprotocol/server-filesystem").
    Every other argument is dropped: args carry paths, URLs and sometimes tokens. The value after a flag
    ("--token s3cr3t") is never taken for the package, and a shell's arguments are a command line, not one."""
    toks: List[str] = []
    if isinstance(command, (str, int)) and not isinstance(command, bool):
        c = str(command)
        u = c.strip().strip("\"'")
        # one absolute path whose folders hold spaces ("C:\Program Files\nodejs\npx.cmd")
        toks = [u] if _ABS_PATH.match(u) and not re.search(r"\s", re.split(r"[\\/]", u)[-1]) else c.split()
    if isinstance(args, list):
        toks += [str(a) for a in args if isinstance(a, (str, int)) and not isinstance(a, bool)]
    if not toks:
        return None
    exe = re.split(r"[\\/]", toks[0].strip("\"'"))[-1][:64]
    pkg, prev = None, ""
    for t in toks[1:] if exe.lower() not in _SHELLS else []:
        flag_value = prev.startswith("-") and "=" not in prev and (prev not in _BOOL_FLAGS or _SECRET_FLAG.match(prev))
        if not t.startswith("-") and not flag_value and _PKG.match(t) and not _ABS_PATH.match(t) \
                and "=" not in t.split("@")[0] and not _SECRET_TOK.match(t):
            pkg = t
            break
        prev = t
    return f"{exe} {pkg[:120]}" if pkg else exe or None


def _clean_mcp(v: Any) -> List[Dict[str, Any]]:
    out = []
    for m in v if isinstance(v, list) else []:
        if not isinstance(m, dict):
            continue
        name, command = _s(m.get("name"), 128), _mcp_command(m.get("command"), m.get("args"))
        if name or command:
            out.append({"name": name, "command": command})
    return out[:_MAX_MCP]


def _clean_gpu(v: Any) -> List[Dict[str, Any]]:
    out = []
    for g in v if isinstance(v, list) else []:
        if isinstance(g, dict) and _s(g.get("model"), 120):
            procs = [p for p in (_s(x, 64) for x in (g.get("ai_processes") or []) if isinstance(x, str)) if p][:10]
            out.append({"model": _s(g.get("model"), 120), "vram_mb": _int(g.get("vram_mb"), 0, 10 ** 7), "ai_processes": procs})
    return out[:_MAX_GPU]


def _iso_or_none(v: Any) -> Optional[str]:
    s = _s(v, 40)
    if not s:
        return None
    try:
        datetime.fromisoformat(s.replace("Z", "+00:00"))
        return s
    except ValueError:
        return None


def clean_item(raw: Any, source: str) -> Optional[Dict[str, Any]]:
    """One collector item -> the stored fields, or None when it is not a catalogue product."""
    if not isinstance(raw, dict):
        return None
    e = entry(_s(raw.get("key"), 64))
    if e is None:
        return None
    user = _s(raw.get("user"), 128)
    users = [u for u in (_s(x, 128) for x in (raw.get("users") or []) if isinstance(x, str)) if u]
    out: Dict[str, Any] = {
        "key": e["key"], "category": e["category"],
        "users": _users(([user] if user else []) + users),
        "name": _s(raw.get("name"), 200) or e["name"], "version": _s(raw.get("version"), 64),
        "running": raw.get("running") if isinstance(raw.get("running"), bool) else None,
        "listen": _clean_listen(raw.get("listen"), source), "models": _clean_models(raw.get("models")),
        "mcp_servers": _clean_mcp(raw.get("mcp_servers")),
    }
    # source-specific extras (§8.12 / §8.15): traffic volume, last sighting, confidence, repo-relative path
    if _int(raw.get("bytes"), 0, 10 ** 18) is not None:
        out["bytes"] = _int(raw.get("bytes"), 0, 10 ** 18)
    if _iso_or_none(raw.get("last_seen")):
        out["last_seen"] = _iso_or_none(raw.get("last_seen"))
    if raw.get("confidence") in ("likely", "confirmed"):
        out["confidence"] = raw["confidence"]
    rp = _s(raw.get("repo_path"), 300)
    if rp and not _ABS_PATH.match(rp) and ".." not in rp.replace("\\", "/").split("/"):
        out["repo_path"] = rp
    if source == "cloud":   # §8.13: one item per catalogue key, its cloud resources listed under it
        res = _clean_cloud(raw.get("cloud"))
        out["resources"] = [res] if res else []
        out["name"] = e["name"]
    return out


_CLOUD_STR = {"provider": 16, "region": 64, "resource_id": 512, "name": 200, "model": 200, "model_version": 64,
              "sku": 64, "scope_id": 512, "scope_name": 200, "status": 32, "access": 32}
_CLOUD_BOOL = ("public_network_access", "private_endpoint", "guardrail_attached", "key_auth_enabled",
               "logging_enabled")


def _clean_cloud(v: Any) -> Optional[Dict[str, Any]]:
    """One cloud resource, allow-listed (None = not measured). Needs a resource_id."""
    if not isinstance(v, dict):
        return None
    out: Dict[str, Any] = {k: _s(v.get(k), n) for k, n in _CLOUD_STR.items()}
    if not out["resource_id"]:
        return None
    out["capacity"] = _int(v.get("capacity"), 0, 10 ** 9)
    out.update({k: v[k] if isinstance(v.get(k), bool) else None for k in _CLOUD_BOOL})
    return out


def _users(names: Iterable[str]) -> List[str]:
    """Deduplicated (case-insensitive), sorted, capped at MAX_USERS."""
    seen: Dict[str, str] = {}
    for n in names:
        if n and n.lower() not in seen:
            seen[n.lower()] = n
    return sorted(seen.values(), key=str.lower)[:MAX_USERS]


_FIELDS = ("name", "version", "running", "listen", "models", "mcp_servers", "bytes", "last_seen", "confidence",
           "repo_path", "gpus", "resources")
MAX_RESOURCES = 200              # cloud resources kept per item


# ─── derived items (installed software) ──────────────────────────────────────

def software_key_for(sw: Dict[str, Any]) -> Optional[str]:
    """Catalogue key of one detected_software_json entry (by name / publisher, else its software_key)."""
    k = match_software(sw.get("name"), sw.get("publisher"))
    if k is None and entry(sw.get("software_key")):
        k = entry(sw.get("software_key"))["key"]
    return k


def _browser_extension_items(software_facts: Any) -> Dict[str, Dict[str, Any]]:
    """AI browser extensions from the host agent's browser reads: software_facts[<browser>].properties
    .extensions.data = [{id, name, version, user, profile}] (written by software_track.store_host_facts)."""
    out: Dict[str, Dict[str, Any]] = {}
    for browser, fact in (software_facts.items() if isinstance(software_facts, dict) else []):
        props = fact.get("properties") if isinstance(fact, dict) else None
        exts = props.get("extensions") if isinstance(props, dict) else None
        data = exts.get("data") if isinstance(exts, dict) else None
        for ext in data if isinstance(data, list) else []:
            if not isinstance(ext, dict):
                continue
            k = match_browser_extension(ext.get("name"))
            if not k:
                continue
            e = entry(k)
            it = out.setdefault(k, {"key": k, "category": e["category"], "users": [], "name": e["name"],
                                    "version": None, "running": None, "listen": [], "models": [],
                                    "mcp_servers": []})
            user = _s(ext.get("user"), 64)
            if user and user not in it["users"] and len(it["users"]) < MAX_USERS:
                it["users"].append(user)
    return out


def derive_items(detected_software: Any, software_facts: Any = None) -> Optional[Dict[str, Dict[str, Any]]]:
    """AI items read off the installed-software list (machine-wide: no user) and the host agent's browser
    extension reads (per user). None when the host has neither."""
    ext_items = _browser_extension_items(software_facts)
    if not isinstance(detected_software, list):
        return ext_items or None
    out: Dict[str, Dict[str, Any]] = dict(ext_items)
    for sw in detected_software:
        if not isinstance(sw, dict):
            continue
        k = software_key_for(sw)
        if k and k not in out:
            e = entry(k)
            out[k] = {"key": k, "category": e["category"], "users": [], "name": e["name"],
                            "version": _s(sw.get("version"), 64), "running": None, "listen": [], "models": [],
                            "mcp_servers": []}
    return out


def tag_software(detected_software: Any) -> Tuple[Any, bool]:
    """detected_software_json with ai_key / ai_category on AI entries (every other field kept). (list, changed).
    An AI entry with no software_key (the OS agent sends raw names) also gets the catalogue key as its
    software_key, unless another entry already holds it, so "Track as asset" (setup-software, which looks the
    entry up by software_key) finds it and the tracked child's os_normalized is the catalogue key."""
    if not isinstance(detected_software, list):
        return detected_software, False
    taken = {sw.get("software_key") for sw in detected_software if isinstance(sw, dict) and sw.get("software_key")}
    out, changed = [], False
    for sw in detected_software:
        if not isinstance(sw, dict):
            out.append(sw)
            continue
        k = software_key_for(sw)
        want = {"ai_key": k, "ai_category": entry(k)["category"]} if k else {}
        give_key = bool(k) and not sw.get("software_key") and k not in taken
        if not give_key and all(sw.get(f) == want.get(f) for f in ("ai_key", "ai_category")):
            out.append(sw)
            continue
        new = {f: v for f, v in sw.items() if f not in ("ai_key", "ai_category")}
        new.update(want)
        if give_key:
            new["software_key"] = k
            taken.add(k)
        out.append(new)
        changed = True
    return out, changed


def software_keys(host) -> Dict[str, str]:
    """ai_key -> software_key of the host's detected_software entry carrying it (the tracked one first, else
    the first listed). Keys with no such entry (probe / network-only items) are absent."""
    out: Dict[str, str] = {}
    rows = [sw for sw in host.detected_software_json or []
            if isinstance(sw, dict) and sw.get("ai_key") and sw.get("software_key")]
    for sw in sorted(rows, key=lambda sw: not sw.get("promoted_asset_id")):   # stable: tracked first
        out.setdefault(sw["ai_key"], sw["software_key"])
    return out



def ai_item_for(host, software_key: Optional[str]) -> Optional[Dict[str, Any]]:
    """The AI item behind one installed program of this host (software pages, /assets/<host>/software/<key>):
    the item whose detected_software row carries ``software_key``, else the item whose catalogue key it is.
    A copy with ``row_id`` added (GET /ai-inventory/items/{row_id} has the full detail + findings); None if not AI."""
    if not software_key:
        return None
    items = {i["key"]: i for i in _items_of(host) if i.get("status") != "removed"}
    key = next((k for k, sk in software_keys(host).items() if sk == software_key), None)
    if key not in items:
        e = entry(software_key)
        key = e["key"] if e else None
    it = items.get(key) if key else None
    return {**it, "row_id": row_id(host.id, it)} if it else None

# ─── merge ───────────────────────────────────────────────────────────────────

def _collect(items: Iterable[Any], source: str, gpu: Any) -> Dict[str, Dict[str, Any]]:
    """One collection keyed by catalogue key; the same product reported per user is one item with its users."""
    out: Dict[str, Dict[str, Any]] = {}
    for raw in items:
        it = clean_item(raw, source)
        if it is None:
            continue
        prev = out.get(it["key"])
        if prev is None:
            out[it["key"]] = it
            continue
        for f, cap in (("listen", _MAX_LISTEN), ("models", _MAX_MODELS), ("mcp_servers", _MAX_MCP),
                       ("resources", MAX_RESOURCES)):
            if f in it:
                prev[f] = (prev.get(f, []) + [x for x in it[f] if x not in prev.get(f, [])])[:cap]
        prev["users"] = _users(prev["users"] + it["users"])
        if it["running"] is not None:
            prev["running"] = bool(prev["running"] or it["running"])
        prev["version"] = prev["version"] or it["version"]
    gpus = _clean_gpu(gpu)
    if gpus:
        e = entry("gpu")
        out["gpu"] = {"key": "gpu", "category": e["category"], "users": [], "name": gpus[0]["model"],
                      "version": None, "running": any(g["ai_processes"] for g in gpus), "listen": [],
                      "models": [], "mcp_servers": [], "gpus": gpus}
    return out


def _merge(by: Dict[str, Dict[str, Any]], batch: Dict[str, Dict[str, Any]], src: str,
           iso: str, stats: Dict[str, int], not_collected: Iterable[str] = ()) -> None:
    """Apply one FULL collection of `src`: upsert what it saw, count a miss for what it did not (except keys
    in `not_collected`: the part of the collection that could not be read this time).
    Users are kept per source and the item's `users` is their union, so a source that stops seeing a user
    (or the item) takes its users with it."""
    not_collected = set(not_collected)
    for mk, it in batch.items():
        cur = by.get(mk)
        if cur is None:
            if len(by) >= MAX_ITEMS and not _evict_removed(by):
                continue   # host cap reached with nothing removed to make room
            cur = {**it, "sources": {}, "status": "present", "removed_at": None}
            by[mk] = cur
            stats["created"] += 1
        else:
            stats["updated"] += 1
            collector_owned = any(s != DERIVED for s in cur.get("sources") or {})
            if not (src == DERIVED and collector_owned):   # collector items win over derived ones
                for f in _FIELDS:
                    if f in it:
                        cur[f] = it[f]
        prev = (cur.get("sources") or {}).get(src) or {}
        cur["sources"] = {**(cur.get("sources") or {}),
                          src: {"first_seen": prev.get("first_seen") or iso, "last_seen": iso, "last_missed_count": 0,
                                "users": it.get("users") or []}}
        cur["users"] = _users(u for s in cur["sources"].values() for u in s.get("users") or [])
        if cur.get("status") == "removed":
            cur["status"], cur["removed_at"] = "present", None
    for mk, cur in by.items():
        if mk in batch or mk in not_collected or src not in (cur.get("sources") or {}):
            continue
        srcs = dict(cur["sources"])
        miss = int(srcs[src].get("last_missed_count") or 0) + 1
        if miss >= MISSES_TO_DROP:
            srcs.pop(src)
        else:
            srcs[src] = {**srcs[src], "last_missed_count": miss}
        cur["sources"] = srcs
        cur["users"] = _users(u for s in srcs.values() for u in s.get("users") or [])
        if not srcs and cur.get("status") != "removed":
            cur["status"], cur["removed_at"] = "removed", iso
            stats["removed"] += 1


def _evict_removed(by: Dict[str, Dict[str, Any]]) -> bool:
    gone = [mk for mk, it in by.items() if it.get("status") == "removed"]
    if not gone:
        return False
    del by[min(gone, key=lambda mk: by[mk].get("removed_at") or "")]
    return True


# ─── scoring (F9) ────────────────────────────────────────────────────────────

def _third_party_model(name: str) -> bool:
    n = name.lower()
    return "/" in n or n.startswith(("hf.co", "huggingface"))


def factor_scores(item: Dict[str, Any]) -> Dict[str, float]:
    """0-1 per factor; a factor with nothing to measure is left out (= not measured, never "safe")."""
    from .findings import TOOL_CATEGORIES, approval_status
    e = entry(item["key"]) or {}
    out: Dict[str, float] = {}
    evals = [r for r in (item.get("evaluations") or {}).values() if isinstance(r, dict) and r.get("gate") in ("pass", "fail")]
    if evals:
        out["evaluation"] = max(EVALUATION_SCORE.get(r.get("severity"), 0.6) if r["gate"] == "fail" else 0.0 for r in evals)
    if "resources" in item:     # cloud resources: the same booleans the cloud findings use
        for factor, field in (("exposure", "public_network_access"), ("secrets_exposure", "key_auth_enabled")):
            seen = [r[field] for r in item["resources"] if isinstance(r.get(field), bool)]
            if seen:
                out[factor] = 1.0 if any(seen) else 0.0
        return out
    exposed = bool(exposed_listens(item["key"], item.get("listen")))
    if item.get("listen"):
        out["exposure"] = 1.0 if exposed else 0.0
    if item.get("category") in TOOL_CATEGORIES:
        out["approval"] = APPROVAL_SCORE.get(approval_status(item), 0.6)
    if item.get("mcp_servers"):
        out["mcp_capability"] = 1.0 if any(mcp_is_shell(m) for m in item["mcp_servers"]) else 0.5
    if item.get("models"):
        # unvetted hub / community models weigh more than a curated library pull; origin unknown = half
        out["model_source"] = 1.0 if any(_third_party_model(m["name"]) for m in item["models"]) else 0.5
    if exposed and item["key"] in _NO_AUTH:
        out["secrets_exposure"] = 1.0    # an unauthenticated API on the network: models and prompts readable by anyone
    elif e.get("deployment") == "cloud":
        out["secrets_exposure"] = 0.5    # prompts and pasted data leave the estate
    level = item["assessment"].get("level") if isinstance(item.get("assessment"), dict) else None
    if level in ASSESSMENT_SCORE:
        out["assessment"] = ASSESSMENT_SCORE[level]
    return out


def _weighted(fs: Dict[str, float]) -> float:
    return sum(FACTOR_WEIGHTS[k] * v for k, v in fs.items())


def approval_note(items: List[Dict[str, Any]]) -> Optional[str]:
    """What the approval factor says on Risk Posture: every rejected tool with its reason, else the unreviewed ones."""
    from .findings import approval_status, rejection_reason
    scored = [i for i in items if "approval" in (i.get("factor_scores") or {})]
    rejected = [i for i in scored if approval_status(i) == "rejected"]
    if rejected:
        return "; ".join(f"AI tool rejected: {i.get('name') or i['key']}"
                         + (f" — reason: {rejection_reason(i)}" if rejection_reason(i) else "") for i in rejected)
    unreviewed = [i.get("name") or i["key"] for i in scored if approval_status(i) == "unreviewed"]
    return f"AI tool not reviewed: {', '.join(unreviewed)}" if unreviewed else None


def _rollup(items: List[Dict[str, Any]], iso: str) -> Dict[str, Any]:
    present = [i for i in items if i.get("status") != "removed"]
    fs: Dict[str, float] = {}
    for i in present:
        for k, v in (i.get("factor_scores") or {}).items():
            fs[k] = max(fs.get(k, 0.0), v)
    top = max(present, key=lambda i: _weighted(i.get("factor_scores") or {}), default=None)
    note = approval_note(present)
    return {"factor_scores": fs, "factor_notes": {"approval": note} if note else {}, "riskiest_key": top["key"] if top else None, "items": len(present),
            "exposed": sum(1 for i in present if i.get("exposed")), "scored_at": iso}


def _score(items: List[Dict[str, Any]], tenant_id: int, host_id: int, amap, iso: str) -> None:
    from .approval import approval_for
    for it in items:
        a = approval_for(None, tenant_id, it["key"], host_id, _map=amap)
        it["approval"] = {"status": a["status"], "conditions": a["conditions"]}
        public = any(r.get("public_network_access") is True for r in it.get("resources") or [])
        it["exposed"] = (bool(exposed_listens(it["key"], it.get("listen"))) or public) and it.get("status") != "removed"
        if it["exposed"]:
            it["first_exposed_at"] = it.get("first_exposed_at") or iso   # start of this exposure episode
        else:
            it.pop("first_exposed_at", None)
        it["factor_scores"] = factor_scores(it) if it.get("status") != "removed" else {}
        note = approval_note([it])
        it["factor_notes"] = {"approval": note} if note else {}   # a tracked child's own Risk Posture reads this
        it["scored_at"] = iso


# ─── tracked children ────────────────────────────────────────────────────────

def tracked_children(db: Session, host, keys: Iterable[str], kids: Optional[list] = None) -> Dict[str, Any]:
    """key -> the child asset the operator tracked for it (Track as asset), by promoted_asset_id on the tagged
    software entry, else a child of the host whose os_normalized is the key. `kids` = the host's children
    when the caller already loaded them."""
    from grc.models import ITAsset
    keys = set(keys)
    if not keys:
        return {}
    promoted = {}
    for sw in host.detected_software_json or []:
        if isinstance(sw, dict) and sw.get("promoted_asset_id") and software_key_for(sw) in keys:
            promoted.setdefault(software_key_for(sw), sw["promoted_asset_id"])
    if kids is None:
        kids = db.query(ITAsset).filter(ITAsset.tenant_id == host.tenant_id, ITAsset.parent_asset_id == host.id).all()
    by_id = {k.id: k for k in kids}
    out = {k: by_id[i] for k, i in promoted.items() if i in by_id}
    for k in kids:
        if k.os_normalized in keys and k.os_normalized not in out:
            out[k.os_normalized] = k
    return out


def _write_children(children: Dict[str, Any], items: List[Dict[str, Any]], host_id: int) -> None:
    by_key = {i["key"]: i for i in items}
    for key, child in children.items():
        blk = {**copy.deepcopy(by_key[key]), "host_asset_id": host_id}
        pp = child.platform_properties if isinstance(child.platform_properties, dict) else {}
        if pp.get("ai") != blk:
            child.platform_properties = {**pp, "ai": blk}


# ─── entry points ────────────────────────────────────────────────────────────

def row_id(host_id: int, item: Dict[str, Any]) -> str:
    return f"{host_id}:{item['key']}"


def _items_of(host) -> List[Dict[str, Any]]:
    pp = host.platform_properties if isinstance(host.platform_properties, dict) else {}
    return [copy.deepcopy(i) for i in (pp.get("ai_items") or []) if isinstance(i, dict) and i.get("key")]


def _store(db: Session, host, items: List[Dict[str, Any]], amap, now: datetime) -> Dict[str, Any]:
    """Score, write host (+ tags, + tracked children), flush. Returns the tracked map."""
    iso = now.isoformat()
    _score(items, host.tenant_id, host.id, amap, iso)
    pp = host.platform_properties if isinstance(host.platform_properties, dict) else {}
    new_pp = {**pp, "ai_items": items, "ai_rollup": _rollup(items, iso)}
    host.platform_properties = new_pp
    tagged, changed = tag_software(host.detected_software_json)
    if changed:
        host.detected_software_json = tagged
    children = tracked_children(db, host, {i["key"] for i in items})
    _write_children(children, items, host.id)
    db.flush()
    return children


def ingest_ai_items(db: Session, host_asset, items: Optional[List[Any]], source: str, *, gpu: Any = None,
                    now: Optional[datetime] = None, not_collected: Iterable[str] = (),
                    listen_read: bool = True) -> Dict[str, Any]:
    """Merge one collection into the host's AI items. `items=None` = this source did not collect (nothing is
    counted missing); a list (even empty) = a full collection, except the catalogue keys in `not_collected`
    (a part the collector could not read this time: kept as they are, no miss). `listen_read=False` = the host's
    port list could not be read: each item keeps the ports known before. Derived items from the host's
    installed software are refreshed on every call. NEVER commits (flush only), so it is safe inside a caller's
    begin_nested(); the caller commits, then runs sync_ai_findings(db, host) at a top-level point when
    findings_due. Returns {created, updated, removed, ids, findings_due}."""
    if source not in SOURCES:
        raise ValueError(f"unknown AI source {source!r}")
    from grc.services.asset_change_log import change_source
    from .approval import approval_map
    now = now or datetime.utcnow()
    iso = now.isoformat()
    stats = {"created": 0, "updated": 0, "removed": 0}
    existing = _items_of(host_asset)
    by = {i["key"]: i for i in existing}
    before = {i["key"]: {"exposed": bool(i.get("exposed")),
                         "models": {m.get("name") for m in i.get("models") or [] if isinstance(m, dict)}}
              for i in existing}
    collected = None if items is None else _collect(items if isinstance(items, list) else [], source, gpu)
    if not listen_read:
        for it in (collected or {}).values():
            it["listen"] = (by.get(it["key"]) or {}).get("listen") or []
    derived = derive_items(host_asset.detected_software_json,
                           (host_asset.platform_properties or {}).get("software_facts")
                           if isinstance(host_asset.platform_properties, dict) else None)
    with change_source(_CHANGE_SOURCE[source]):
        if collected is not None:
            _merge(by, collected, source, iso, stats, not_collected)
        if derived is not None:
            _merge(by, derived, DERIVED, iso, stats)
        if not by:
            return {**stats, "ids": [], "findings_due": False}
        merged = list(by.values())
        _store(db, host_asset, merged, approval_map(db, host_asset.tenant_id), now)
        _emit(db, host_asset.tenant_id, _events(host_asset, before, merged))
    return {**stats, "ids": [row_id(host_asset.id, i) for i in merged], "findings_due": True}


def sync_ai_findings(db: Session, host) -> int:
    """Write the host's current AI findings and close the ones whose condition no longer holds. May commit:
    call it at a top-level point after the caller's own transaction is committed. Returns rows written."""
    from .findings import sync_findings
    items = _items_of(host)
    children = tracked_children(db, host, {i["key"] for i in items}) if items else {}
    return sync_findings(db, host.tenant_id, host, items, {k: c.id for k, c in children.items()})


def sync_after_commit(db: Session, hosts: Iterable[Any]) -> None:
    """Post-commit findings step for callers that ingested inside their own transaction (agentless collect,
    probe resolve). Hosts without AI items are skipped; one host's failure is rolled back and logged and the
    rest still sync (its next ingest syncs again)."""
    for host in hosts:
        if host is None or not _items_of(host):
            continue
        try:
            sync_ai_findings(db, host)
        except Exception:  # noqa: BLE001 — findings must never fail the caller's run
            db.rollback()
            logger.warning("ai_inventory: findings sync failed for asset %s", getattr(host, "id", None), exc_info=True)


def rescore(db: Session, host, *, now: Optional[datetime] = None, amap=None) -> None:
    """Re-apply approvals and scores to a host's items (+ tracked children). Never commits; findings are
    synced separately with sync_ai_findings after the caller commits."""
    from .approval import approval_map
    items = _items_of(host)
    if items:
        _store(db, host, items, amap if amap is not None else approval_map(db, host.tenant_id), now or datetime.utcnow())


def hosts_with_ai(db: Session, tenant_id: int, host_ids: Optional[Iterable[int]] = None) -> list:
    """Assets carrying AI items. Text pre-filter on the JSON column (portable: PostgreSQL and SQLite), then exact."""
    from grc.models import ITAsset
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                 cast(ITAsset.platform_properties, String).like('%"ai_items"%'))
    if host_ids is not None:
        q = q.filter(ITAsset.id.in_(list(host_ids)))
    return [a for a in q.all() if isinstance(a.platform_properties, dict) and a.platform_properties.get("ai_items")]


def refresh_hosts(db: Session, tenant_id: int, key: str, *, host_id: Optional[int] = None,
                  user_id: Optional[int] = None) -> list:
    """Retroactive approval change: rescore every host carrying `key` (or just `host_id`). Never commits.
    Returns the hosts touched (caller commits, then runs sync_ai_findings on each)."""
    from grc.services.asset_change_log import mark_source
    from .approval import approval_map
    amap = approval_map(db, tenant_id)
    touched = []
    for host in hosts_with_ai(db, tenant_id, [host_id] if host_id else None):
        if any(i.get("key") == key for i in host.platform_properties.get("ai_items") or []):
            mark_source(host, "manual", user_id=user_id)
            rescore(db, host, amap=amap)
            touched.append(host)
    return touched


def category_label(cat: Optional[str]) -> str:
    return CATEGORIES.get(cat or "", cat or "")


# ─── governance on live modules (F16) ────────────────────────────────────────

def _change_item(host, key: str, change) -> bool:
    """Apply change(item) to a copy of the host's AI item `key` and store the list again (new dicts, so the change
    journal sees it). False when the host has no such item. Never commits; the caller rescores."""
    items = _items_of(host)
    hit = next((i for i in items if i["key"] == key), None)
    if hit is None:
        return False
    change(hit)
    host.platform_properties = {**host.platform_properties, "ai_items": items}
    return True


def set_assessment(db: Session, host, key: str, assessment: Optional[Dict[str, Any]]) -> bool:
    """Write (with None: clear) the CISO-approved criticality assessment {level, total, assessed_at, ...} on a
    host's AI item and rescore the host (the "assessment" factor). Never commits. False when the item is gone."""
    def change(it):
        if assessment is None:
            it.pop("assessment", None)
        else:
            it["assessment"] = dict(assessment)
    if not _change_item(host, key, change):
        return False
    rescore(db, host)
    return True


def set_evaluation(db: Session, host, key: str, model: str, record: Dict[str, Any]) -> bool:
    """Store the latest LLM evaluation gate of `model` on the host's AI item `key` (ai_evaluations) and rescore
    the host (the "evaluation" factor; sync_ai_findings then raises or closes the gate finding). Never commits.
    False when the item is gone, or when it already holds a newer evaluation of the model (results out of order)."""
    newer = False

    def change(it):
        nonlocal newer
        held = ((it.get("evaluations") or {}).get(model) or {}).get("evaluated_at") or ""
        if held > (record.get("evaluated_at") or ""):
            newer = True
            return
        evals = {k: v for k, v in (it.get("evaluations") or {}).items() if k != model}
        keep = sorted(evals.items(), key=lambda kv: kv[1].get("evaluated_at") or "")[-(MAX_EVALUATIONS - 1):]
        it["evaluations"] = {**dict(keep), model: dict(record)}
    if not _change_item(host, key, change) or newer:
        return False
    rescore(db, host)
    return True


MAX_USE_CASES = 50   # per item


def link_usecase(db: Session, tenant_id: int, keys: Iterable[Any], use_case: Dict[str, Any]) -> Dict[str, Any]:
    """Record an approved AI use case {ticket, owner, purpose, approved_at} on the AI item of every host that carries
    one of `keys`. Keys the catalogue does not know, or no host carries, are ignored. Linking the same ticket again
    replaces its entry. Never commits. Returns {keys: [the keys linked], hosts: hosts changed}."""
    from grc.services.asset_change_log import mark_source
    wanted = {entry(k)["key"] for k in keys if isinstance(k, str) and entry(k)}
    uc = {"ticket": use_case.get("ticket"), "owner": _s(use_case.get("owner"), 255),
          "purpose": _s(use_case.get("purpose"), 1000), "approved_at": _s(use_case.get("approved_at"), 40)}

    def change(it):
        rest = [u for u in it.get("use_cases") or [] if isinstance(u, dict) and u.get("ticket") != uc["ticket"]]
        it["use_cases"] = (rest + [dict(uc)])[-MAX_USE_CASES:]

    linked, hosts = set(), 0
    for host in hosts_with_ai(db, tenant_id) if wanted else []:
        hit = {k for k in wanted if _change_item(host, k, change)}
        if hit:
            linked |= hit
            hosts += 1
            mark_source(host, "system")
            _write_children(tracked_children(db, host, hit), _items_of(host), host.id)
    db.flush()
    return {"keys": sorted(linked), "hosts": hosts}


_LEGAL = re.compile(r"\b(incorporated|inc|llc|l l c|ltd|limited|pbc|corp|corporation|co|company|gmbh|sas|sa|plc|bv|ag|opco)\b")


def supplier_norm(name: Any) -> str:
    """A company name for matching: lower case, punctuation and legal-form words (Inc, LLC, PBC...) dropped."""
    t = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower())
    return " ".join(_LEGAL.sub(" ", t).split())


def contracts_for_provider(db: Session, tenant_id: int, key: str) -> List[Dict[str, Any]]:
    """This tenant's Help Desk contracts whose supplier is the AI item's provider: supplier_name equal (ignoring case,
    punctuation and legal form) to the catalogue provider or one of its supplier_aliases. A provider of "various"
    (a family of products from many vendors) matches nothing."""
    e = entry(key) or {}
    names = {supplier_norm(n) for n in [e.get("provider")] + list(e.get("supplier_aliases") or [])
             if n and n != "various"} - {""}
    if not names:
        return []
    from grc.modules.contracts.models import Contract
    from grc.modules.contracts.service import effective_status
    rows = (db.query(Contract).filter(Contract.tenant_id == tenant_id, Contract.supplier_name.isnot(None))
            .order_by(Contract.id).all())
    return [{"id": c.id, "reference": c.reference, "title": c.title, "status": effective_status(c),
             "matched_name": c.supplier_name} for c in rows if supplier_norm(c.supplier_name) in names]
