"""Credential-free AI service probe (F4): finds exposed LLM / AI web APIs on a
swept host from the network. GET only: never POST (no generation, no model pulls).

Fingerprints: GET /api/version, /api/tags (Ollama), /v1/models (OpenAI-compatible:
LM Studio, vLLM, LocalAI), and the "/" page title (Open WebUI, ComfyUI, Gradio).
A port only becomes an item when a catalogue entry for that port is confirmed by
its fingerprint path or its name in the page title, so an ordinary Tomcat on 8080
or a Node app on 3000 is not reported as AI.

Refuses link-local, cloud-metadata, unspecified and multicast addresses (the
url_guard refusal with allow_private=True) and loopback, even inside scope.
"""
from __future__ import annotations

import http.client
import ipaddress
import logging
import re
from typing import Any, Dict, List, Optional

AI_PORTS = frozenset({11434, 1234, 8000, 8080, 7860, 8188, 3000})
_PATHS = ("/api/version", "/api/tags", "/v1/models", "/")
_BODY_CAP = 65536
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_ALLOW_LOOPBACK = False  # tests flip this to probe a stub server on 127.0.0.1
logger = logging.getLogger(__name__)


def ai_discovery_on(db, tenant_id: int) -> bool:
    """The tenant's ai_discovery_enabled switch. No ai_inventory module → on (the
    default); a failure reading it → off, so an unreadable switch never probes."""
    try:
        from grc.modules.ai_inventory.service import ai_discovery_enabled
    except ImportError:
        return True
    try:
        return bool(ai_discovery_enabled(db, tenant_id))
    except Exception:  # noqa: BLE001
        logger.warning("ai_probe: could not read ai_discovery_enabled for tenant %s", tenant_id, exc_info=True)
        return False


def _refused(ip: str) -> Optional[str]:
    from grc.modules.connectors.url_guard import _unwrap, refusal
    try:
        reason = refusal(ip, allow_private=True)
        addr = _unwrap(ipaddress.ip_address(ip.split("%")[0]))
    except ValueError:
        return "not an IP address"
    if reason:
        return reason
    if addr.is_loopback and not _ALLOW_LOOPBACK:
        return "a loopback address"
    return None


def _get(ip: str, port: int, path: str, timeout: float) -> Optional[str]:
    """One plain-HTTP GET; the body (capped) on 2xx, else None. No redirects followed."""
    conn = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Accept": "application/json, text/html"})
        resp = conn.getresponse()
        if not 200 <= resp.status < 300:
            return None
        return resp.read(_BODY_CAP).decode("utf-8", errors="replace")
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def _identify(port: int, answers: Dict[str, str], parsed: Dict[str, dict]) -> Optional[dict]:
    """The catalogue entry this port's answers confirm, or None."""
    from grc.modules.compliance_plugins.services.ai_agentless import _entries, _fp_paths, _match_port
    entries = _entries()
    root = answers.get("/") or ""
    m = _TITLE_RE.search(root)
    label = (m.group(1) if m else root[:200]).strip().lower()
    cands = [entries[k] for k in _match_port(port) if k in entries]
    for e in cands:  # name in the page title is the strongest signal
        if label and str(e.get("name") or "").lower() and str(e["name"]).lower() in label:
            return e
    for e in cands:
        if set(_fp_paths(e)) & set(parsed):
            return e
    return None


def probe_ai_ports(ip: str, open_ports: List[int], timeout: float = 2.0) -> List[Dict[str, Any]]:
    """§3 AI items (source="probe") for the AI ports open on `ip`. Never raises."""
    ports = sorted(AI_PORTS & {int(p) for p in (open_ports or []) if str(p).isdigit()})
    if not ports or _refused(ip):
        return []
    from grc.modules.compliance_plugins.services.ai_agentless import parse_model_listing
    items: List[Dict[str, Any]] = []
    for port in ports:
        try:
            answers = {p: b for p in _PATHS if (b := _get(ip, port, p, timeout)) is not None}
            parsed = {p: r for p, b in answers.items() if p != "/" and (r := parse_model_listing(b))}
            entry = _identify(port, answers, parsed)
        except Exception:  # noqa: BLE001 — one port must never sink the sweep
            continue
        if not entry:
            continue
        models: List[dict] = []
        version = None
        for r in parsed.values():
            version = version or r.get("version")
            models += [m for m in r.get("models") or [] if m not in models]
        items.append({
            "key": entry["key"], "category": entry.get("category"), "name": entry.get("name") or entry["key"],
            "version": version, "evidence": [f"probe:{port}{p}" for p in answers],
            "running": True, "listen": [{"port": port, "bind": ip}], "models": models[:200],
            "users": [], "mcp_servers": [], "source": "probe",
        })
    return items
