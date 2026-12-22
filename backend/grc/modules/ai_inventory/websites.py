"""The one AI website list (ai_websites.json): each AI tool's web domains (catalogue.py), its network-watch service
(ai_observability/net_usage.py AI_SERVICES), web category and risk (Shadow AI), API-key provider and browser-extension
names. Plain data, no imports from the rest of CAIVA, so catalogue.py and net_usage.py both read it."""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional

_PATH = os.path.join(os.path.dirname(__file__), "ai_websites.json")
CATEGORIES = ("chat", "coding", "image", "meeting", "writing", "search", "api", "media")
RISKS = ("low", "medium", "high")


@lru_cache(maxsize=1)
def _data() -> Dict[str, Any]:
    with open(_PATH, encoding="utf-8") as f:
        d = json.load(f)
    for s in d["sites"]:
        if s["key"] is None and not (s.get("watch_only") and s.get("net")):
            raise ValueError("ai_websites.json: an entry without a key must be a watch_only service")
        if s["category"] not in CATEGORIES or s["risk"] not in RISKS:
            raise ValueError(f"ai_websites.json: bad category or risk for {s['key'] or s['net']['key']}")
    return d


def version() -> str:
    return _data()["version"]


def sites() -> List[Dict[str, Any]]:
    return [dict(s) for s in _data()["sites"]]


def site(key: Optional[str]) -> Optional[Dict[str, Any]]:
    return next((s for s in _data()["sites"] if key and s["key"] == key), None)


def domains(key: str) -> tuple:
    """A catalogue product's web domains (catalogue.py `domains`)."""
    return tuple((site(key) or {}).get("domains") or ())


def new_sites() -> List[Dict[str, Any]]:
    """Website-only tools: their own catalogue entry (they carry a provider)."""
    return [s for s in sites() if s.get("provider")]


@lru_cache(maxsize=1)
def net_services() -> Dict[str, Dict[str, Any]]:
    """The network watch's services (net_usage.AI_SERVICES): key -> name, domain suffixes, extra host names. A
    website-only tool without its own `net` is watched under its catalogue key."""
    out: Dict[str, Dict[str, Any]] = {}
    for s in _data()["sites"]:
        n = s.get("net") or ({"key": s["key"], "name": s["name"], "domains": s["domains"]} if s.get("provider") else None)
        if n:
            out[n["key"]] = {"name": n["name"], "domains": list(n["domains"]), **({"resolve": list(n["resolve"])} if n.get("resolve") else {})}
    return out


@lru_cache(maxsize=1)
def net_to_key() -> Dict[str, str]:
    """Network-watch service key -> catalogue key (watch-only services have none)."""
    return {(s.get("net") or {}).get("key") or s["key"]: s["key"] for s in _data()["sites"]
            if s["key"] and (s.get("net") or s.get("provider"))}


def key_for_net(service: Optional[str]) -> Optional[str]:
    return net_to_key().get(service or "")


def key_for_provider(provider: Optional[str]) -> Optional[str]:
    """Catalogue key of an API-key provider (ai_keys): openai -> chatgpt."""
    return _data()["key_providers"].get((provider or "").lower())


@lru_cache(maxsize=1)
def _ext_matchers() -> List[tuple]:
    return [(re.compile(p, re.I), s["key"]) for s in _data()["sites"] for p in s.get("ext") or []]


def key_for_extension(name: Optional[str]) -> Optional[str]:
    """The AI tool a browser extension belongs to, by its manifest name (Grammarly, Monica, ...), or None."""
    n = " ".join(str(name or "").split())
    return next((k for rx, k in _ext_matchers() if n and rx.search(n)), None)

