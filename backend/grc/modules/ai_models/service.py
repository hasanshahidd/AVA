"""AI model connections (plan §8.21): checks, storage, Test, model lists and "create from AI inventory".

Rules shared with Administration → AI provider (rca.ai.settings): a key is stored encrypted and bound to the
provider and address it was entered for, so changing either drops it unless a new one comes with the change
(a saved key can never be sent to a new address); answers carry only api_key_set and the last four characters.
Cloud providers take https only; self-hosted servers (Ollama, OpenAI-compatible, TGI) may use http and may take
no key. A literal IP address is checked against the egress rules when saved; every connection is checked again
when made (adapters.py).
"""
from __future__ import annotations

import ipaddress
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from grc.modules.helpdesk_native.rca.ai import egress
from grc.modules.helpdesk_native.rca.ai.settings import (_API_VERSION, AZURE_API_VERSION, AZURE_HOSTS, MAX_MODEL_CHARS,
                                                         MAX_URL_CHARS, InvalidSettings, _numeric, _plain, checked_key)

from . import adapters
from .models import CAIVA_SOURCE
from .adapters import DEFAULT_URLS, PROVIDERS, SELF_HOSTED, ModelCallError
from .models import AiModelConnection

MAX_NAME_CHARS = 120
MAX_MODELS = 200
TEST_PROMPT = "Reply with the word OK."
TEST_MAX_TOKENS = 16    # 1 is too few for models that spend tokens thinking first: they refuse with "limit reached"
TEST_TIMEOUT_S = 15.0
_MODEL_FILE = (".gguf", ".safetensors", ".bin", ".pt", ".pth", ".ckpt", ".onnx")


logger = logging.getLogger(__name__)


class NameTaken(ValueError):
    """Another connection of the tenant has this name."""


# ─── checks ──────────────────────────────────────────────────────────────────

def _base_url(provider: str, value: Any, allow_private: bool) -> str:
    name = PROVIDERS[provider]
    text = value.strip().rstrip("/") if isinstance(value, str) else ""
    if not text:
        if provider in DEFAULT_URLS:
            return DEFAULT_URLS[provider]
        raise InvalidSettings(f"{name} needs the service's address.")
    if len(text) > MAX_URL_CHARS or not _plain(text):
        raise InvalidSettings("The address is too long or holds spaces.")
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 -- a port that is not a number raises here
    except ValueError as exc:
        raise InvalidSettings("The address is not a valid URL.") from exc
    secure_only = provider not in SELF_HOSTED
    if parts.scheme not in (("https",) if secure_only else ("http", "https")) or not parts.hostname:
        raise InvalidSettings("The address must start with https://." if secure_only
                              else "The address must start with http:// or https://.")
    if parts.username or parts.password:
        raise InvalidSettings("Put the key in the API key field, not in the address.")
    if parts.query or parts.fragment:
        raise InvalidSettings("The address takes no query (?) or fragment (#).")
    host = parts.hostname
    if provider == "azure_openai" and not host.endswith(AZURE_HOSTS):
        raise InvalidSettings("An Azure OpenAI endpoint ends in .openai.azure.com or .cognitiveservices.azure.com.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is None and _numeric(host):
        raise InvalidSettings("Write an IPv4 address as four decimal numbers, such as 10.20.0.15.")
    reason = egress.refused(literal, private_ok=allow_private) if literal is not None else None
    if reason:
        raise InvalidSettings(f"CAIVA may not connect there: it is {reason}.")
    if provider in ("ollama", "huggingface_tgi") and parts.path in ("", "/"):
        text += "/v1"                       # their OpenAI-compatible API
    if provider == "anthropic" and text.endswith("/v1"):
        text = text[:-3]                    # the adapter adds /v1/messages
    return text


def _models(value: Any) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise InvalidSettings("Models are a list of names.")
    out: List[str] = []
    for m in value:
        m = m.strip() if isinstance(m, str) else ""
        if not m or len(m) > MAX_MODEL_CHARS or not _plain(m):
            raise InvalidSettings(f"A model name has no spaces and at most {MAX_MODEL_CHARS} characters.")
        if m not in out:
            out.append(m)
    if len(out) > MAX_MODELS:
        raise InvalidSettings(f"At most {MAX_MODELS} models per connection.")
    return out


def entered(*, name: Any, provider: Any, base_url: Any = None, api_version: Any = None, models: Any = None,
            allow_private_network: Any = False) -> Dict[str, Any]:
    """Checked connection fields without the key. Raises InvalidSettings."""
    if provider not in PROVIDERS:
        raise InvalidSettings(f"The provider must be one of {', '.join(PROVIDERS)}.")
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > MAX_NAME_CHARS:
        raise InvalidSettings(f"Name the connection in at most {MAX_NAME_CHARS} characters.")
    if not isinstance(allow_private_network, bool):
        raise InvalidSettings("Allow private network is on or off.")
    version = None
    if provider == "azure_openai":
        version = api_version.strip() if isinstance(api_version, str) and api_version.strip() else AZURE_API_VERSION
        if not _API_VERSION.match(version):
            raise InvalidSettings("The API version looks like 2024-10-21 or 2025-04-01-preview.")
    return {"name": name, "provider": provider, "base_url": _base_url(provider, base_url, allow_private_network),
            "api_version": version, "models": _models(models), "allow_private_network": allow_private_network}


def _needs_key(provider: str) -> bool:
    return provider not in SELF_HOSTED


# ─── storage ─────────────────────────────────────────────────────────────────

def view(c: AiModelConnection) -> Dict[str, Any]:
    """What answers carry; never the key."""
    return {"id": c.id, "name": c.name, "provider": c.provider, "provider_label": PROVIDERS.get(c.provider, c.provider),
            "base_url": c.base_url, "api_version": c.api_version,
            "api_key_set": bool(c.api_key_enc) or c.source == CAIVA_SOURCE,
            "api_key_hint": "CAIVA" if c.source == CAIVA_SOURCE else c.api_key_hint,
            "caiva_key": c.source == CAIVA_SOURCE, "models": list(c.models or []),
            "allow_private_network": bool(c.allow_private_network), "source": c.source, "ai_item_ref": c.ai_item_ref,
            "watch_usage": bool(c.watch_usage), "usage_key_set": bool(c.usage_key_enc), "usage_key_hint": c.usage_key_hint,
            "usage_pulled_at": _iso(c.usage_pulled_at), "usage_error": c.usage_error,
            "created_by": c.created_by, "created_at": _iso(c.created_at), "updated_at": _iso(c.updated_at)}


def audited(c: Optional[AiModelConnection]) -> Optional[Dict[str, Any]]:
    """The audit trail's picture of a connection: no key, no hint."""
    if c is None:
        return None
    v = view(c)
    return {k: v[k] for k in ("name", "provider", "base_url", "api_version", "api_key_set", "models",
                              "allow_private_network", "source", "ai_item_ref")}


def _iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def get(db: Session, tenant_id: int, conn_id: int) -> Optional[AiModelConnection]:
    """A tenant's connection (what F17 / F18 pass to adapters.chat)."""
    return db.query(AiModelConnection).filter(AiModelConnection.tenant_id == tenant_id,
                                              AiModelConnection.id == conn_id).first()


def listed(db: Session, tenant_id: int) -> List[AiModelConnection]:
    return (db.query(AiModelConnection).filter(AiModelConnection.tenant_id == tenant_id)
            .order_by(AiModelConnection.name).all())


def _name_free(db: Session, tenant_id: int, name: str, own_id: Optional[int] = None) -> None:
    q = db.query(AiModelConnection.id).filter(AiModelConnection.tenant_id == tenant_id, AiModelConnection.name == name)
    if own_id is not None:
        q = q.filter(AiModelConnection.id != own_id)
    if q.first():
        raise NameTaken("Another connection already has this name.")


def create(db: Session, tenant_id: int, user_id: Optional[int], fields: Dict[str, Any], api_key: Optional[str],
           source: str = "manual", ai_item_ref: Optional[str] = None) -> AiModelConnection:
    """Add a connection. Never commits. Raises InvalidSettings, NameTaken."""
    key = checked_key(api_key)
    if _needs_key(fields["provider"]) and not key:
        raise InvalidSettings(f"Enter the API key for {PROVIDERS[fields['provider']]}.")
    _name_free(db, tenant_id, fields["name"])
    c = AiModelConnection(tenant_id=tenant_id, created_by=user_id, source=source, ai_item_ref=ai_item_ref, **fields)
    c.seal(key or None)
    db.add(c)
    db.flush()
    return c


def update(db: Session, c: AiModelConnection, fields: Dict[str, Any], api_key: Optional[str]) -> bool:
    """Change a connection. ``api_key``: None keeps the saved key when provider and address stay the same (else it
    is dropped), "" removes it (allowed for every provider: revoking a leaked key; calls then fail until a key is
    entered), anything else replaces it. Never commits. Returns whether the key changed.
    Raises InvalidSettings, NameTaken."""
    if c.source == CAIVA_SOURCE:       # CAIVA's key: only the name and model list change
        if (fields["provider"], fields["base_url"]) != (c.provider, c.base_url) or api_key:
            raise InvalidSettings("CAIVA's own AI keeps its provider, address and key: delete it to stop using it.")
        _name_free(db, c.tenant_id, fields["name"], c.id)
        c.name, c.models = fields["name"], fields["models"]
        db.flush()
        return False
    key = checked_key(api_key)
    same_service = (fields["provider"], fields["base_url"]) == (c.provider, c.base_url)
    keep = key is None and same_service and bool(c.api_key_enc)
    if _needs_key(fields["provider"]) and not (key or keep or key == ""):
        raise InvalidSettings(f"Enter the API key for {PROVIDERS[fields['provider']]}."
                              + ("" if same_service or not c.api_key_enc else
                                 " The saved key was entered for another provider or address."))
    _name_free(db, c.tenant_id, fields["name"], c.id)
    old = c.secret() if keep else None
    had = bool(c.api_key_enc)
    if fields["provider"] != c.provider:
        c.seal_usage(None)              # a usage key belongs to one provider
    for k, v in fields.items():
        setattr(c, k, v)
    c.seal(old if keep else (key or None))
    db.flush()
    return bool(key) or (had and not keep)


CAIVA_NAME = "CAIVA's own model"
OLD_CAIVA_NAMES = ("CAIVA AI (built in)",)   # what the built-in account was called before (owner 2026-12-14)
CAIVA_MODELS = ["gpt-4o-mini", "gpt-4o"]


def ensure_caiva_name(engine) -> int:
    """Start-up data fix (per tenant engine, idempotent): the built-in account still under an old name is renamed
    CAIVA_NAME, unless the tenant already has a connection of that name. Returns the rows renamed."""
    from sqlalchemy import bindparam, inspect as sa_inspect, text
    table = AiModelConnection.__tablename__
    if not sa_inspect(engine).has_table(table):
        return 0
    with engine.begin() as conn:
        return conn.execute(text(
            f"UPDATE {table} SET name = :new WHERE source = :src AND name IN :old AND NOT EXISTS "
            f"(SELECT 1 FROM {table} o WHERE o.tenant_id = {table}.tenant_id AND o.name = :new)"
        ).bindparams(bindparam("old", expanding=True)),
            {"new": CAIVA_NAME, "src": CAIVA_SOURCE, "old": list(OLD_CAIVA_NAMES)}).rowcount or 0


def caiva_account(db: Session, tenant_id: int) -> Optional[AiModelConnection]:
    return (db.query(AiModelConnection)
            .filter(AiModelConnection.tenant_id == tenant_id, AiModelConnection.source == CAIVA_SOURCE).first())


def use_caiva(db: Session, tenant_id: int, user_id: Optional[int]) -> tuple:
    """The tenant's one account on CAIVA's own OpenAI key (made on first use). Never commits.
    Returns (account, made). Raises InvalidSettings when the server has no key, NameTaken."""
    from grc.config import get_openai_api_key
    if not get_openai_api_key():
        raise InvalidSettings("CAIVA's own AI key is not set on this server.")
    own = caiva_account(db, tenant_id)
    if own is not None:
        return own, False
    _name_free(db, tenant_id, CAIVA_NAME)
    c = AiModelConnection(tenant_id=tenant_id, created_by=user_id, source=CAIVA_SOURCE, name=CAIVA_NAME,
                          provider="openai", base_url=DEFAULT_URLS["openai"], models=list(CAIVA_MODELS))
    db.add(c)
    db.flush()
    return c, True


CAIVA_ROUTE = "caiva-chat"
_ROUTE_BAD = re.compile(r"[^A-Za-z0-9._:/-]+")
MAX_ROUTE_CHARS = 100


def _route_name(model: str, conn_name: str, taken: set) -> str:
    """A free route name for a model: the model id, else "<connection>-<model>", else that with -2, -3…
    (the gateway's route-name rule: starts with a letter or digit, then letters, digits and . _ : / -)."""
    def clean(s: str) -> str:
        return _ROUTE_BAD.sub("-", s).strip("-._:/")[:MAX_ROUTE_CHARS] or "model"
    for name in (clean(model), clean(f"{clean(conn_name)}-{clean(model)}")):
        if name not in taken:
            return name
    n = 2
    while (name := f"{clean(conn_name)[:40]}-{clean(model)[:MAX_ROUTE_CHARS - 46]}-{n}") in taken:
        n += 1
    return name


def has_routes(db: Session, c: AiModelConnection) -> bool:
    from grc.ai_gateway.customer.models import AiGatewayRoute
    return db.query(AiGatewayRoute.id).filter(AiGatewayRoute.tenant_id == c.tenant_id,
                                              AiGatewayRoute.connection_id == c.id).first() is not None


def add_routes(db: Session, c: AiModelConnection, models: List[str], user_id: Optional[int]) -> List[str]:
    """One enabled gateway route per model that has none on this connection yet ("Add your own key" makes the
    routes too, owner 2026-12-14). Never commits. Returns the names made."""
    from grc.ai_gateway.customer.models import AiGatewayRoute
    rows = db.query(AiGatewayRoute.name, AiGatewayRoute.connection_id, AiGatewayRoute.model).filter(
        AiGatewayRoute.tenant_id == c.tenant_id).all()
    taken = {r.name for r in rows}
    routed = {r.model for r in rows if r.connection_id == c.id}
    made: List[str] = []
    for m in models:
        if m in routed:
            continue
        name = _route_name(m, c.name, taken)
        db.add(AiGatewayRoute(tenant_id=c.tenant_id, name=name, connection_id=c.id, model=m, enabled=True,
                              created_by=user_id, description=f"Made with the connection {c.name}"[:300]))
        taken.add(name)
        routed.add(m)
        made.append(name)
    db.flush()
    return made


def drop_routes(db: Session, c: AiModelConnection) -> List[str]:
    """Delete a connection's routes and take their names off every key's route list (a key limited only to them
    then reaches no route, never every route). Never commits. Returns the names deleted."""
    from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayRoute
    rows = db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == c.tenant_id,
                                           AiGatewayRoute.connection_id == c.id).all()
    names = {r.name for r in rows}
    if not names:
        return []
    for k in db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == c.tenant_id, AiGatewayKey.allowed_routes.isnot(None)):
        if names & set(k.allowed_routes or []):
            k.allowed_routes = sorted(n for n in k.allowed_routes if n not in names)
    for r in rows:
        db.delete(r)
    db.flush()
    return sorted(names)


def ensure_caiva(db: Session, tenant_id: int) -> None:
    """CAIVA's AI is built in (owner 2026-12-14, case 1a): when the server has its key, every tenant has the account
    and a ready route "caiva-chat" without anyone clicking. Nothing is spent until an admin gives someone a gateway
    key. Made once (a route the admin later deletes stays deleted); commits only when it made something."""
    from grc.config import get_openai_api_key
    if not get_openai_api_key() or caiva_account(db, tenant_id) is not None:
        return
    from grc.ai_gateway.customer.models import AiGatewayRoute
    try:
        with db.begin_nested():
            c, _ = use_caiva(db, tenant_id, None)
            if not db.query(AiGatewayRoute.id).filter(AiGatewayRoute.tenant_id == tenant_id,
                                                      AiGatewayRoute.name == CAIVA_ROUTE).first():
                db.add(AiGatewayRoute(tenant_id=tenant_id, name=CAIVA_ROUTE, connection_id=c.id, model=CAIVA_MODELS[0],
                                      description="CAIVA's own AI (built in): no key to enter, CAIVA pays"))
        db.commit()
    except (NameTaken, InvalidSettings, SQLAlchemyError) as exc:   # name taken, a race, an older DB: never breaks the page
        db.rollback()
        logger.warning("CAIVA's built-in AI not added for tenant %s: %s", tenant_id, exc)


# ─── Test and model lists ────────────────────────────────────────────────────

def test(c: AiModelConnection, model: Optional[str] = None) -> Dict[str, Any]:
    """One real short request: {ok, message, model, latency_ms}. Uses ``model``, else the first declared model,
    else the first one the service lists."""
    try:
        if not model:
            model = (c.models or [None])[0] or (adapters.list_models(c, timeout=TEST_TIMEOUT_S) or [None])[0]
        if not model:
            return {"ok": False, "message": "Enter a model name: the service lists none.", "model": None,
                    "latency_ms": None}
        out = adapters.chat(c, [{"role": "user", "content": TEST_PROMPT}], model=model, max_tokens=TEST_MAX_TOKENS,
                            timeout=TEST_TIMEOUT_S)
    except ModelCallError as exc:
        if "output limit was reached" in str(exc):     # the key and model were accepted: only the short test answer ran out
            return {"ok": True, "message": "The service accepted the key and model (the short test answer hit its token limit).",
                    "model": model, "latency_ms": None}
        return {"ok": False, "message": str(exc), "model": model, "latency_ms": None}
    shown = out["raw_model"] if isinstance(out["raw_model"], str) and out["raw_model"].strip() else model
    return {"ok": True, "message": f"The service answered in {out['latency_ms']} ms.", "model": shown[:200],
            "latency_ms": out["latency_ms"]}


def models_of(c: AiModelConnection) -> Dict[str, Any]:
    """{models, listed, message}: what the service lists, else the declared names with why."""
    try:
        return {"models": adapters.list_models(c), "listed": True, "message": None}
    except ModelCallError as exc:
        return {"models": list(c.models or []), "listed": False, "message": str(exc)}


# ─── create from AI inventory ────────────────────────────────────────────────

_AZURE_DEPLOYMENT = "azure_openai.deployment"
_ANY_HOST = {"", "0.0.0.0", "::", "[::]", "*", "network"}
_LOOPBACK_BIND = ("127.", "::1", "[::1]", "localhost")


def _api_port(key: str) -> Optional[int]:
    """The port of the item's OpenAI-compatible API (catalogue fingerprints), None when it has none."""
    from grc.modules.ai_inventory.catalogue import entry
    if key == "ollama":
        return 11434
    e = entry(key) or {}
    return next((f["port"] for f in e.get("fingerprints") or [] if f.get("path") == "/v1/models"), None)


def offerable(item: Dict[str, Any]) -> bool:
    """Whether an AI inventory item is a model server (or an F14 Azure OpenAI deployment) a connection can use."""
    if not isinstance(item, dict) or item.get("status") == "removed":
        return False
    if item.get("key") == _AZURE_DEPLOYMENT:
        return bool(item.get("resources"))
    return _api_port(item.get("key") or "") is not None and item.get("running") is True


def _host_part(address: str) -> str:
    return f"[{address}]" if ":" in address else address


def _reachable(item: Dict[str, Any], host_ip: Optional[str]) -> tuple:
    """(address, port, note): where CAIVA can reach the item's API, or (None, None, why not)."""
    from grc.modules.ai_inventory.catalogue import entry
    port = _api_port(item["key"])
    listen = [l for l in item.get("listen") or [] if isinstance(l, dict) and isinstance(l.get("port"), int)]
    on_port = [l for l in listen if l["port"] == port]
    if not on_port and (entry(item["key"]) or {}).get("category") == "local_model_server":
        on_port = listen                    # a model server moved to another port
    if not on_port:
        return None, port, "Its API port was not seen listening: enter the address the server answers on."
    for l in on_port:
        bind = str(l.get("bind") or "").strip()
        if bind.startswith(_LOOPBACK_BIND):
            continue
        address = host_ip if bind in _ANY_HOST else bind
        if address:
            return address, l["port"], None
    return None, port, ("It listens only on the host itself, so CAIVA cannot reach it: bind it to a network "
                        "address (for Ollama, OLLAMA_HOST=0.0.0.0) or enter another address.")


def _private(address: Optional[str]) -> bool:
    try:
        return address is not None and not ipaddress.ip_address(address.strip("[]")).is_global
    except ValueError:
        return False


def prefill(db: Session, tenant_id: int, item_id: str) -> Dict[str, Any]:
    """A connection draft from an AI inventory item ("{host_id}:{key}"), not saved: the page opens it in the form.
    Raises LookupError (no such item) and ValueError (an item that is no model server)."""
    from grc.modules.ai_inventory.service import hosts_with_ai
    parts = item_id.split(":", 1)
    if len(parts) != 2 or not parts[0].isdigit():
        raise LookupError("The item id is {host_id}:{key}.")
    hosts = hosts_with_ai(db, tenant_id, [int(parts[0])])
    host = hosts[0] if hosts else None
    item = next((i for i in (host.platform_properties.get("ai_items") or []) if i.get("key") == parts[1]), None) \
        if host else None
    if item is None:
        raise LookupError("AI item not found.")
    if not offerable(item):
        raise ValueError("This AI item is not a model server CAIVA can connect to.")
    host_name = host.host_name or host.name
    notes: List[str] = []
    draft: Dict[str, Any] = {"source": "ai_inventory", "ai_item_ref": item_id, "api_version": None}
    if item["key"] == _AZURE_DEPLOYMENT:
        res = [r for r in item.get("resources") or [] if isinstance(r, dict) and r.get("name")]
        accounts = sorted({r.get("scope_name") for r in res if r.get("scope_name")})
        draft.update(provider="azure_openai", base_url=None, allow_private_network=False,
                     models=sorted({r["name"] for r in res})[:MAX_MODELS],
                     name=f"Azure OpenAI {accounts[0]}" if len(accounts) == 1 else f"Azure OpenAI on {host_name}")
        notes.append("Enter the resource's endpoint (Keys and Endpoint in the Azure portal) and a key: the cloud "
                     "inventory does not read them. The models are the deployment names found"
                     + (f" in {', '.join(accounts)}." if accounts else "."))
        return {**draft, "notes": notes}
    address, port, why = _reachable(item, host.ip_address)
    if why:
        notes.append(why)
    provider = "ollama" if item["key"] == "ollama" else "openai_compatible"
    base = f"http://{_host_part(address)}:{port}" + ("" if provider == "ollama" else "/v1") if address else None
    private = _private(address)
    if private:
        notes.append("The server is on a private network address, so the connection allows the private network.")
    models = [m["name"] for m in item.get("models") or [] if isinstance(m, dict) and isinstance(m.get("name"), str)
              and not m["name"].lower().endswith(_MODEL_FILE)]
    draft.update(provider=provider, base_url=base, allow_private_network=private, models=models[:MAX_MODELS],
                 name=f"{item.get('name') or item['key']} on {host_name}"[:MAX_NAME_CHARS])
    return {**draft, "notes": notes}
