"""Investigate one failing check (Coroot agent skills / PerformanceMonitor MCP idea): what is wrong,
the likely cause, the fix and the evidence. Read-only: it only reads stored results.

Always builds an evidence-based explanation from the check catalogue and the stored detail. When the
workspace has an OpenAI key configured (the same one the CAIVA chatbot uses), the model rewrites it in
plain language from the SAME evidence; host names and query text are not sent.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from .findings import RULES

logger = logging.getLogger(__name__)

CAUSES: Dict[str, str] = {
    "availability": "The service is down, the host or network path is unreachable, or the monitoring login was rejected.",
    "version_support": "The installed major version has passed (or is close to) the vendor's end of support.",
    "connections": "The application opens more connections than it closes (leak), or there is no connection pool.",
    "blocking": "A session holds locks inside a long or forgotten transaction while others wait for the same rows.",
    "long_running": "A query without a suitable index, or an application that leaves transactions open.",
    "replication_lag": "The replica cannot apply changes as fast as the primary produces them (I/O, network, long queries).",
    "top_queries": "Statements read far more data than they return: missing indexes or a poor plan.",
    "deadlocks": "Two transactions lock the same objects in a different order.",
    "wraparound": "Autovacuum cannot freeze old rows fast enough, often because a long transaction holds back the horizon.",
    "dead_tuples": "Autovacuum runs too rarely for how often these tables change.",
    "wal_archiving": "archive_command fails (destination full, permissions, network).",
    "backup_full": "The backup job failed or is no longer scheduled.",
    "backup_log": "Log backups are missing for databases in FULL recovery.",
    "tablespace_usage": "Data growth reached the datafiles' maximum size.",
    "fra_usage": "Archived logs and backups are not being deleted after they are backed up.",
    "memory": "The data set grows without key expiry, or maxmemory is set too low.",
    "interfaces_down": "A cable, the peer port or a recent change took an enabled port down.",
    "reachable": "The service is stopped, blocked by a firewall, or its DNS name no longer resolves.",
    "tls_expiry": "The certificate was not renewed (or the chain is incomplete).",
}


def _evidence(check: Dict[str, Any], history: List[Dict[str, Any]], items: bool = True) -> List[str]:
    out = [f"Current value: {check.get('value')} {check.get('unit', '')} (status {check.get('status')}, thresholds {check.get('thresholds')})"]
    det = {k: v for k, v in (check.get("detail") or {}).items() if not k.startswith("_")}
    for k, v in det.items():
        if isinstance(v, list):
            out.append(f"{k.replace('_', ' ')}: {len(v)} item(s)" + (f", first: {json.dumps(v[0], default=str)[:200]}" if v and items else ""))
        elif v not in (None, "") and (items or isinstance(v, (int, float))):
            out.append(f"{k.replace('_', ' ')}: {v}")
    vals = [h.get("value") for h in history if h.get("value") is not None]
    if len(vals) >= 2:
        out.append(f"Recent values (oldest first): {', '.join(str(v) for v in vals[-8:])}")
    return out


def rule_based(check: Dict[str, Any], history: List[Dict[str, Any]]) -> Dict[str, Any]:
    key = check.get("key")
    sev, fix = RULES.get(key, ("medium", "Review the detail and the vendor documentation for this metric."))
    status = check.get("status")
    problem = (f"{check.get('label')} is {('CRITICAL' if status == 'crit' else 'WARNING' if status == 'warn' else status)}"
               f" ({check.get('value')} {check.get('unit', '')}).")
    if status in ("error", "n_a"):
        problem = f"{check.get('label')} could not be evaluated: {(check.get('detail') or {}).get('note', '')}"
    return {"problem": problem, "cause": CAUSES.get(key, "The measured value crossed the configured threshold."),
            "fix": fix, "severity_if_persistent": sev, "evidence": _evidence(check, history), "source": "rules"}


def _llm(base: Dict[str, Any], engine: str, check: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from grc.config import get_openai_api_key, get_openai_base_url, get_openai_model
    key = get_openai_api_key()
    if not key:
        return None
    try:
        from openai import OpenAI
        kw: Dict[str, Any] = {"api_key": key}
        if get_openai_base_url():
            kw["base_url"] = get_openai_base_url()
        prompt = {"engine": engine, "check": check.get("label"), "status": check.get("status"), "value": check.get("value"),
                  "unit": check.get("unit"), "thresholds": check.get("thresholds"), "evidence": _evidence(check, [], items=False),
                  "known_cause": base["cause"], "known_fix": base["fix"]}
        resp = OpenAI(**kw).chat.completions.create(
            model=get_openai_model("gpt-4o-mini"), temperature=0.1, max_tokens=500, timeout=30,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": (
                "You are a senior DBA / network engineer. Using ONLY the evidence given, explain a failing health "
                "check to an operator. Reply as JSON with keys problem, cause, fix (each 1-3 plain sentences). "
                "Never suggest destructive commands without saying to do it under change control.")},
                      {"role": "user", "content": json.dumps(prompt, default=str)}])
        out = json.loads(resp.choices[0].message.content or "{}")
        if all(isinstance(out.get(k), str) and out[k] for k in ("problem", "cause", "fix")):
            return {**base, **{k: out[k] for k in ("problem", "cause", "fix")}, "source": "ai"}
    except Exception as exc:  # noqa: BLE001 - fall back to the rule-based answer
        logger.warning("db health AI investigation failed: %s", exc)
    return None


def investigate(engine: str, check: Dict[str, Any], history: List[Dict[str, Any]], use_ai: bool = True) -> Dict[str, Any]:
    base = rule_based(check, history)
    return (_llm(base, engine, check) if use_ai else None) or base
