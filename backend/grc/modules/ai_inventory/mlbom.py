"""ML-BOM (F15, plan §8.15): an asset's AI items as a CycloneDX 1.6 JSON document, built by hand (no library).

Components: AI SDKs / libraries (type "library", exact purl when the version is pinned), runtimes / apps /
tools ("application"), GPUs ("device"), every model name or model file ("machine-learning-model"), and MCP
servers as "services". Removed items are left out. User names, paths outside the repo and config values are
never written.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .catalogue import CATALOGUE_VERSION, entry
from .findings import approval_status

_LIB = {"python_library": "pypi", "js_library": "npm", "go_library": "golang"}
_EXACT = re.compile(r"v?\d+(\.\d+)*([.+-][\w.+-]*)?")


def _purl(e: Dict[str, Any], version: Optional[str]) -> Optional[str]:
    eco = _LIB.get(e.get("category"))
    pkg = ((e.get("pip") or e.get("npm") or e.get("gomod") or [None])[0]) if eco else None
    if not pkg:
        return None
    name = quote(pkg, safe="/") if eco != "pypi" else pkg.lower()
    return f"pkg:{eco}/{name}" + (f"@{quote(version, safe='')}" if version else "")


def _props(**kv: Any) -> List[Dict[str, str]]:
    return [{"name": f"caiva:ai:{k}", "value": str(v)} for k, v in kv.items() if v not in (None, "", [])]


def build_mlbom(asset, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    pp = asset.platform_properties if isinstance(asset.platform_properties, dict) else {}
    items = [i for i in pp.get("ai_items") or [] if isinstance(i, dict) and i.get("key") and i.get("status") != "removed"]
    components: List[Dict[str, Any]] = []
    services: List[Dict[str, Any]] = []
    deps: List[Dict[str, Any]] = []
    for it in items:
        e = entry(it["key"]) or {}
        ref = f"ai:{it['key']}"
        version = it.get("version")
        exact = version if version and _EXACT.fullmatch(version) else None
        model_refs = []
        for n, m in enumerate(it.get("models") or []):
            mref = f"{ref}:model:{n}"
            model_refs.append(mref)
            components.append({"type": "machine-learning-model", "bom-ref": mref, "name": m.get("name"),
                               "properties": _props(size_bytes=m.get("size_bytes"), found=m.get("root_label"), item=it["key"])})
        for n, s in enumerate(it.get("mcp_servers") or []):
            services.append({"bom-ref": f"{ref}:mcp:{n}", "name": s.get("name") or s.get("command") or "mcp-server",
                             "properties": _props(mcp_command=s.get("command"), item=it["key"])})
        if it.get("category") in ("model_file", "mcp_config"):
            continue   # the models / servers above are the substance; the grouping item adds nothing
        comp: Dict[str, Any] = {
            "type": "library" if it.get("category") in _LIB else "device" if it.get("category") == "gpu" else "application",
            "bom-ref": ref, "name": it.get("name") or e.get("name") or it["key"]}
        if exact:
            comp["version"] = exact
        if e.get("provider") and e["provider"] != "various":
            comp["supplier"] = {"name": e["provider"]}
        purl = _purl(e, exact)
        if purl:
            comp["purl"] = purl
        comp["properties"] = _props(key=it["key"], category=it.get("category"), version_spec=None if exact else version,
                                    approval=approval_status(it), exposed=it.get("exposed"), deployment=e.get("deployment"),
                                    repo_path=it.get("repo_path"), sources=",".join(sorted(it.get("sources") or {})))
        components.append(comp)
        if model_refs:
            deps.append({"ref": ref, "dependsOn": model_refs})
    asset_ref = f"asset:{asset.id}"
    bom: Dict[str, Any] = {
        "bomFormat": "CycloneDX", "specVersion": "1.6", "serialNumber": f"urn:uuid:{uuid.uuid4()}", "version": 1,
        "metadata": {
            "timestamp": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tools": {"components": [{"type": "application", "name": "CAIVA AI Discovery", "version": CATALOGUE_VERSION}]},
            "component": {"type": "application" if (asset.asset_type or "") in ("repository", "repo", "code", "source")
                          else "device", "bom-ref": asset_ref, "name": asset.name or asset.host_name or f"asset-{asset.id}"},
        },
        "components": components,
    }
    if services:
        bom["services"] = services
    nested = {r for d in deps for r in d["dependsOn"]}   # models already hang off their SDK / runtime
    deps.insert(0, {"ref": asset_ref, "dependsOn": [c["bom-ref"] for c in components if c["bom-ref"] not in nested]
                    + [s["bom-ref"] for s in services]})
    bom["dependencies"] = deps
    return bom
