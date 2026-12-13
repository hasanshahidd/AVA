"""Going around the gateway: PCs and programs that reached an AI provider's API directly instead of through CAIVA.

Source: the AI network watch (ai_observability/net_usage.py), which records per PC, user and program which AI
service it talked to. Only the services of providers the tenant has an AI model connection for count (those are the
providers the gateway fronts). Left out:
- browsers and the providers' own chat apps (web chat is AI usage, not an API call around the gateway);
- the CAIVA server itself (its own and the gateway's upstream calls), found by this server's host name and addresses.
The watch records the service, not the exact host name (api.openai.com vs chatgpt.com), so a program here reached
the provider by some address of it; the program name tells an API client (python, node, an app) from the rest.

Findings (on request, POST /ai-gateway/bypass/findings): one per PC and provider on the PC's asset, through the AI
inventory's finding row and the pentest writer that every AI finding uses (source "gateway:ai")."""
from __future__ import annotations

import functools
import socket
from datetime import datetime
from typing import Any, Dict, List, Set, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .stats import iso

# AI model connection provider -> network-watch service (net_usage.AI_SERVICES key)
PROVIDER_SERVICES = {"openai": "openai", "azure_openai": "azure-openai", "anthropic": "anthropic",
                     "gemini": "google-gemini", "mistral": "mistral", "xai": "xai"}
BROWSERS = {"chrome", "msedge", "msedgewebview2", "firefox", "brave", "opera", "vivaldi", "safari", "iexplore", "arc",
            "chromium", "google chrome", "microsoft edge"}
CHAT_APPS = {"chatgpt", "claude", "chatgpt atlas", "comet"}
DEFINITION = "GATEWAY_BYPASS"
ADVICE = "Replace the provider key the bank used before, so only CAIVA holds a working one."
_FIX = (f"{ADVICE} Then point the program at the CAIVA AI gateway with a gateway key (AI gateway > Gateway keys), "
        "and block direct access to the provider's API at the proxy or firewall for everything but the CAIVA server.")


def _program(process: str | None) -> str:
    """The lower-case program name without folder or .exe."""
    name = (process or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    return name[:-4] if name.endswith(".exe") else name


def counts(process: str | None) -> bool:
    """Whether a program's direct use counts as going around the gateway (not a browser or a chat app)."""
    p = _program(process)
    return p not in BROWSERS and p not in CHAT_APPS


@functools.lru_cache(maxsize=1)
def _this_server() -> Tuple[Set[str], Set[str]]:
    """(host names, addresses) of the machine CAIVA runs on."""
    names = {socket.gethostname().lower(), socket.getfqdn().lower()}
    names |= {n.split(".", 1)[0] for n in names}
    try:
        ips = set(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        ips = set()
    return {n for n in names if n}, ips


def server_hosts(db: Session, tenant_id: int) -> Set[int]:
    """The inventory assets that are this CAIVA server."""
    from grc.models import ITAsset as A
    names, ips = _this_server()
    conds = [func.lower(A.host_name).in_(names), func.lower(A.name).in_(names)] + ([A.ip_address.in_(ips)] if ips else [])
    return {i for (i,) in db.query(A.id).filter(A.tenant_id == tenant_id, or_(*conds))}


def services(db: Session, tenant_id: int) -> List[str]:
    """The network-watch services of the providers this tenant has AI model connections for."""
    from grc.modules.ai_models.models import AiModelConnection
    provs = {p for (p,) in db.query(AiModelConnection.provider).filter(AiModelConnection.tenant_id == tenant_id)}
    return sorted({PROVIDER_SERVICES[p] for p in provs if p in PROVIDER_SERVICES})


def rows(db: Session, tenant_id: int, since: datetime, until: datetime) -> List[Dict[str, Any]]:
    from grc.modules.ai_observability.net_usage import direct_use
    skip = server_hosts(db, tenant_id)
    return [r for r in direct_use(db, tenant_id, services(db, tenant_id), since, until)
            if r["host_id"] not in skip and counts(r["process"])]


def view(db: Session, tenant_id: int, since: datetime, until: datetime) -> Dict[str, Any]:
    from grc.modules.ai_observability.models import AiObsNetUsage
    from grc.modules.ai_observability.net_usage import AI_SERVICES
    svc = services(db, tenant_id)
    found = rows(db, tenant_id, since, until) if svc else []
    watching = db.query(AiObsNetUsage.id).filter(AiObsNetUsage.tenant_id == tenant_id).first() is not None
    return {"from": iso(since), "to": iso(until), "services": [{"key": s, "name": AI_SERVICES[s]["name"]} for s in svc],
            "network_watch": watching, "pcs": len({r["host_id"] for r in found}),
            "programs": len({(r["host_id"], r["process"]) for r in found}), "advice": ADVICE,
            "rows": [{**r, "first_seen": iso(r["first_seen"]), "last_seen": iso(r["last_seen"])} for r in found]}


def raise_findings(db: Session, tenant_id: int, found: List[Dict[str, Any]]) -> int:
    """One finding per PC and provider (programs and users in its evidence). Returns the findings written."""
    from grc.models import ITAsset
    from grc.modules.ai_inventory.findings import _row
    from grc.modules.pentest import service as _pt
    groups: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
    for r in found:
        groups.setdefault((r["host_id"], r["service"]), []).append(r)
    hosts = {h.id: h for h in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id,
                                                       ITAsset.id.in_([h for h, _ in groups] or [-1]))}
    by_host: Dict[int, List[Dict[str, Any]]] = {}
    for (host_id, service), group in groups.items():
        host = hosts.get(host_id)
        if host is None:
            continue
        label = host.host_name or host.ip_address or host.name or f"asset-{host.id}"
        name = group[0]["service_name"]
        who = sorted({f"{r['process'] or 'unknown program'}{' (' + r['user'] + ')' if r['user'] else ''}" for r in group})
        last = max(r["last_seen"] for r in group)
        evidence = (f"{', '.join(who[:10])}{' and more' if len(who) > 10 else ''} on {label} reached {name} directly, "
                    f"not through the CAIVA AI gateway (last seen {iso(last)}, seen by the AI network watch; no content "
                    f"is read). Such a program holds a working provider key of its own, outside the gateway's guardrails, "
                    f"budgets and log.")
        item = {"key": f"gateway-bypass:{service}", "name": name, "version": None}
        by_host.setdefault(host.id, []).append(
            _row(host.id, label, item, "gateway", DEFINITION, "medium", f"AI provider used around the gateway: {name}",
                 evidence, _FIX))
    written = 0
    for host_id, items in by_host.items():
        written += _pt._write_rows(db, tenant_id, host_id, _pt._dedup_findings(items))
    return written
