"""Which PCs have a target, and the exact item each PC recorded (the snapshot that is signed to its agent).

"software": a program in the PC's own software list (ITAsset.detected_software_json, agent and agentless alike),
matched on name + publisher exactly (case and spacing aside), any version. The snapshot keeps that PC's install
folders (Windows / macOS) and, on Linux, its package names: the agent acts only inside those, never on a name.
"ai": an AI catalogue tool in the PC's ai_items (the agent finds its programs as the AI sweep does, own folder only).
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import String, cast
from sqlalchemy.orm import Session

from .protected import norm

TYPES = ("software", "ai", "browser_extension", "web_domain")
PACKAGE_SOURCES = ("dpkg", "rpm")


def software_key(name: Any, publisher: Any) -> str:
    return f"{norm(name)}|{norm(publisher)}"


def block_key(target_key: str) -> str:
    """The short, rule-name-safe key a PC uses for a kept-stopped software item."""
    return "sw-" + hashlib.sha256(target_key.encode()).hexdigest()[:16]


def canonical(snapshot: Dict[str, Any]) -> str:
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"))


def digest(target_json: str) -> str:
    return hashlib.sha256((target_json or "").encode()).hexdigest()


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _entries(host, name: str, publisher: str) -> List[Dict[str, Any]]:
    return [e for e in host.detected_software_json or []
            if isinstance(e, dict) and norm(e.get("name")) == name and norm(e.get("publisher")) == publisher]


def software_snapshot(host, entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    locs = sorted({str(e.get("install_location")).strip() for e in entries if str(e.get("install_location") or "").strip()})
    pkgs = sorted({str(e.get("name")).strip() for e in entries
                   if e.get("scope") == "package" and e.get("source") in PACKAGE_SOURCES})
    first = entries[0]
    return {"type": "software", "name": str(first.get("name") or "").strip(),
            "publisher": str(first.get("publisher") or "").strip(), "os": (host.os_family or "").lower(),
            "locations": locs, "packages": pkgs,
            "versions": sorted({str(e.get("version") or "") for e in entries if e.get("version")})}


def ai_snapshot(key: str) -> Dict[str, Any]:
    from grc.modules.ai_inventory.catalogue import entry
    return {"type": "ai", "key": key, "name": (entry(key) or {}).get("name", key)}


def pcs_with(db: Session, tenant_id: int, target_type: str, key: str,
             asset_ids: Optional[Iterable[int]] = None) -> List[Tuple[Any, Dict[str, Any]]]:
    """(host, snapshot) for every PC that has the target now (or only the given PCs)."""
    from grc.models import ITAsset
    if target_type == "ai":
        from grc.modules.ai_inventory.service import hosts_with_ai
        hosts = hosts_with_ai(db, tenant_id, list(asset_ids) if asset_ids is not None else None)
        return [(h, ai_snapshot(key)) for h in hosts
                if any(it.get("key") == key and it.get("status", "present") == "present"
                       for it in h.platform_properties.get("ai_items") or [])]
    name, _, publisher = key.partition("|")
    if not name:
        return []
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                 cast(ITAsset.detected_software_json, String).ilike(_like(name), escape="\\"))
    if asset_ids is not None:
        q = q.filter(ITAsset.id.in_(list(asset_ids)))
    out = []
    for h in q.all():
        found = _entries(h, name, publisher)
        if found:
            out.append((h, software_snapshot(h, found)))
    return out


def display_name(target_type: str, key: str, found: List[Tuple[Any, Dict[str, Any]]]) -> str:
    if found:
        return found[0][1]["name"]
    return ai_snapshot(key)["name"] if target_type == "ai" else key.partition("|")[0]


def check(target_type: str, key: str) -> str:
    """The cleaned key, or ValueError."""
    if target_type not in TYPES:
        raise ValueError(f"target_type must be one of {', '.join(TYPES)}")
    if target_type in ("browser_extension", "web_domain"):
        from .browser import check as browser_check
        return browser_check(target_type, key)
    key = (key or "").strip().lower()
    if target_type == "ai":
        from grc.modules.ai_inventory.catalogue import entry
        if entry(key) is None:
            raise ValueError("unknown AI tool")
        return key
    name, sep, publisher = key.partition("|")
    if not sep or not norm(name) or len(key) > 300:
        raise ValueError("a software target is \"name|publisher\"")
    return software_key(name, publisher)
