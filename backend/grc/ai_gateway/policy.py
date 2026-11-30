"""Open Policy Agent decisions for AI actions (suggest-only, human approval, tool allow-list).

Order: an OPA sidecar when ``AI_GUARDRAILS_OPA_URL`` is set (e.g. ``http://127.0.0.1:8181``) -> the Rego file
evaluated in-process with ``regopy`` (Microsoft rego-cpp) -> a built-in Python copy of the same policy. A
sidecar or evaluator failure never lets an action through unchecked: it falls to the next path.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

REGO_PATH = Path(__file__).parent / "rego" / "caiva_ai.rego"
QUERY = "data.caiva.ai.decision"
_lock = threading.Lock()
_interp: Dict[str, Any] = {}


def build_input(settings: Dict[str, Any], *, action: str, feature: str, tool: Optional[str] = None,
                approved_by: Optional[str] = None) -> Dict[str, Any]:
    from .settings import applies
    g = {}
    for key in ("suggest_only", "human_approval", "tool_allowlist"):
        row = applies(settings, key, feature)
        g[key] = {"on": row is not None, "mode": (row or settings["guardrails"][key])["mode"]}
    g["tool_allowlist"]["tools"] = list(settings["guardrails"]["tool_allowlist"].get("tools") or [])
    out: Dict[str, Any] = {"action": action, "feature": feature, "guardrails": g}
    if tool is not None:
        out["tool"] = tool
    if approved_by:
        out["approved_by"] = approved_by
    return out


def _python_decision(inp: Dict[str, Any]) -> Dict[str, Any]:
    """The same rules as caiva_ai.rego, for when no Rego evaluator is available."""
    g, v = inp["guardrails"], []
    if inp["action"] == "apply_change" and not inp.get("approved_by"):
        if g["suggest_only"]["on"]:
            v.append({"guardrail": "suggest_only", "mode": g["suggest_only"]["mode"],
                      "reason": "The AI may only suggest. It cannot change data by itself."})
        if g["human_approval"]["on"]:
            v.append({"guardrail": "human_approval", "mode": g["human_approval"]["mode"],
                      "reason": "A person must approve this change first."})
    if inp["action"] == "tool_call" and g["tool_allowlist"]["on"] and inp.get("tool") not in g["tool_allowlist"]["tools"]:
        v.append({"guardrail": "tool_allowlist", "mode": g["tool_allowlist"]["mode"],
                  "reason": f"The tool \"{inp.get('tool')}\" is not on the allowed list."})
    return {"allow": not any(x["mode"] == "block" for x in v), "violations": v}


def _regopy_decision(inp: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        with _lock:
            if "rego" not in _interp:
                from regopy import Interpreter
                it = Interpreter()
                it.add_module("caiva_ai", REGO_PATH.read_text(encoding="utf-8"))
                _interp["rego"] = it
            it = _interp["rego"]
            it.set_input(inp)
            out = json.loads(str(it.query(QUERY)))
        return out["expressions"][0]
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI gateway: regopy evaluation failed (%s); using the Python policy", exc)
        return None


def _sidecar_decision(url: str, inp: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        import httpx
        r = httpx.post(url.rstrip("/") + "/v1/data/caiva/ai/decision", json={"input": inp}, timeout=2.0)
        r.raise_for_status()
        return r.json().get("result")
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI gateway: OPA sidecar unreachable (%s); evaluating in-process", exc)
        return None


def decide(inp: Dict[str, Any]) -> Dict[str, Any]:
    """{allow, violations, engine}. ``violations`` is sorted for stable comparison."""
    url = (os.environ.get("AI_GUARDRAILS_OPA_URL") or "").strip()
    for engine, fn in (("opa-sidecar", (lambda: _sidecar_decision(url, inp)) if url else None),
                       ("regopy", lambda: _regopy_decision(inp)),
                       ("python", lambda: _python_decision(inp))):
        if fn is None:
            continue
        out = fn()
        if out is not None:
            v: List[dict] = sorted(out.get("violations") or [], key=lambda x: x["guardrail"])
            return {"allow": bool(out.get("allow", True)), "violations": v, "engine": engine}
    return {**_python_decision(inp), "engine": "python"}  # unreachable; keeps the type checker calm


def engine_name() -> str:
    if (os.environ.get("AI_GUARDRAILS_OPA_URL") or "").strip():
        return "OPA sidecar " + os.environ["AI_GUARDRAILS_OPA_URL"].strip()
    try:
        import regopy  # noqa: F401
        return "regopy (in-process Rego)"
    except Exception:  # noqa: BLE001
        return "built-in Python policy (regopy not installed)"
