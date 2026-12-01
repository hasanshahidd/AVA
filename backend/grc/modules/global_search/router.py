"""Global search + Explore endpoints (beside the older /search/power, which stays as it is).

GET  /search/global?q=&scope=&limit=   the Ctrl+K palette: every module the caller may view, grouped,
                                       each hit with its relation counts. Qualifiers parsed server-side.
POST /search/explore                   a validated query tree (or its text form) -> rows + total +
                                       facets + pivots (+ groups). The Explore page.
GET  /search/schema                    the whitelist the builder renders (only what the caller may view).
GET  /search/software                  the Software register: every installed title, its versions, assets,
                                       open findings in it and its hosts (software.py).

Security: signed-in tenant user (require_auth, like /search/power); results limited per module to what
the caller may view (permissions.py); every loader is tenant-scoped (data.py); a query can only name
what schema.py declares (qparse.validate_tree) — anything else is a 400, a module the caller may not
view is a 403. No SQL is built from input.
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth

from .data import Ctx
from .engine import explore, filter_options, global_search
from .permissions import load_grants
from .qparse import MAX_TEXT_LEN, QueryError, build_tree, default_entity, parse, validate_tree
from .schema import ENTITIES, MAX_LIMIT, PALETTE_ORDER, public_schema
from .software import software_register

router = APIRouter(prefix="/search", tags=["Global search"])


# Rows loaded for one (database, tenants, grants) are reused for a few seconds, so typing in the palette
# does not reload every module on each keystroke. The key carries the database (tenancy is one database
# per tenant) and the caller's exact grants, so a store is never shared across tenants or permission sets.
# shortcut: counts can be up to STORE_TTL seconds behind a write; drop the store if that ever matters.
STORE_TTL, STORE_MAX = 30.0, 8
_stores: Dict[Any, Any] = {}
# The Software register costs seconds on a real estate (every asset's software x its findings), so it is kept longer
# under the same key. shortcut: it can be up to SOFTWARE_TTL behind a scan; "Track as asset" reloads it (?fresh=1).
SOFTWARE_TTL = 300.0
_software: Dict[Any, Any] = {}
# The Filters catalogue (counts of every filter value) costs seconds when the row store is cold, and every page's
# search bar asks for it on mount. Kept per (database, tenants, grants, user) for FILTERS_TTL.
# shortcut: its counts can be up to FILTERS_TTL behind a write, like the row store; shorten it if that ever matters.
FILTERS_TTL = 120.0
_filters: Dict[Any, Any] = {}


def _store_key(db: Session, tids, grants) -> tuple:
    return (str(db.get_bind().url), tuple(sorted(tids or [])), grants.everything, frozenset(grants.names))


def _ctx(db: Session, user: GRCUser, fresh: bool = False) -> Ctx:
    tids, grants = get_user_tenants(user, db), load_grants(db, user)
    key = _store_key(db, tids, grants)
    hit = _stores.get(key)
    if fresh or not hit or time.monotonic() - hit[0] > STORE_TTL:
        hit = _stores[key] = (time.monotonic(), {})
        for old in sorted(_stores, key=lambda k: _stores[k][0])[:-STORE_MAX]:
            _stores.pop(old, None)
    return Ctx(db, tids, grants, user_id=user.id, store=hit[1])


def _fail(e: Exception):
    if isinstance(e, PermissionError):
        raise HTTPException(status_code=403, detail=f"You do not have access to {e}.")
    raise HTTPException(status_code=400, detail=str(e))


@router.get("/global")
def search_global(
    q: str = Query("", max_length=MAX_TEXT_LEN),
    scope: Optional[str] = Query(None, max_length=300, description="Limit to one module (a group key) or several, comma-separated."),
    limit: int = Query(6, ge=1, le=25, description="Hits per module."),
    warm: bool = Query(False, description="Load the caller's modules into the row store and return nothing (sent when the palette opens)."),
    db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    try:
        if warm:            # a query nothing matches still loads every module the caller may view
            global_search(_ctx(db, user), "zz-warm-zz", None, 1)
        out = global_search(_ctx(db, user), q, scope or None, limit) if len(q.strip()) >= 2 else {
            "q": q, "type": None, "groups": [], "skipped": [], "detected": []}
    except (QueryError, PermissionError) as e:
        _fail(e)
    out["took_ms"] = round((time.perf_counter() - t0) * 1000)
    return out


class ExploreIn(BaseModel):
    q: Optional[str] = Field(None, max_length=MAX_TEXT_LEN)       # the text form ...
    query: Optional[Dict[str, Any]] = None                        # ... or the tree (validated; wins when both are sent)
    sort: Optional[str] = Field(None, max_length=40)
    group_by: Optional[str] = Field(None, max_length=40)
    skip: int = Field(0, ge=0, le=1_000_000)
    limit: int = Field(50, ge=1, le=MAX_LIMIT)
    extras: bool = True                                           # facets + pivots (off for CSV pages)


@router.post("/explore")
def search_explore(body: ExploreIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)) -> Dict[str, Any]:
    t0 = time.perf_counter()
    ctx = _ctx(db, user)
    try:
        if body.query is not None:
            tree = validate_tree(body.query, ctx.can)
        else:
            ast = parse(body.q or "")
            tree = build_tree(ast, default_entity(ast), ctx.can)
        out = explore(ctx, tree, skip=body.skip, limit=body.limit, sort=body.sort, group_by=body.group_by, extras=body.extras)
    except (QueryError, PermissionError) as e:
        _fail(e)
    out["took_ms"] = round((time.perf_counter() - t0) * 1000)
    return out


@router.get("/filters")
def search_filters(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)) -> Dict[str, Any]:
    """The Filters panel of the palette and Explore: record types and filter values from the caller's own data, with counts."""
    try:
        key = (*_store_key(db, get_user_tenants(user, db), load_grants(db, user)), user.id)
        hit = _filters.get(key)
        if not hit or time.monotonic() - hit[0] > FILTERS_TTL:
            hit = _filters[key] = (time.monotonic(), filter_options(_ctx(db, user)))
            for old in sorted(_filters, key=lambda k: _filters[k][0])[:-STORE_MAX]:
                _filters.pop(old, None)
        return hit[1]   # shared: callers only serialise it
    except (QueryError, PermissionError) as e:
        _fail(e)


@router.get("/schema")
def search_schema(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)) -> Dict[str, Any]:
    grants = load_grants(db, user)
    entities = public_schema(grants.can)
    return {"entities": entities, "palette": [k for k in PALETTE_ORDER if grants.can(ENTITIES[k].permission)]}


@router.get("/software")
def search_software(
    fresh: bool = Query(False, description="Reload instead of reusing the caller's row store (sent right after a title was tracked as an asset)."),
    db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
) -> Dict[str, Any]:
    """Inventory -> Software: every software title across the inventory (needs the asset inventory view permission;
    the vulnerability numbers only with the vulnerability register view permission)."""
    t0 = time.perf_counter()
    try:
        key = _store_key(db, get_user_tenants(user, db), load_grants(db, user))
        hit = _software.get(key)
        if fresh or not hit or time.monotonic() - hit[0] > SOFTWARE_TTL:
            hit = _software[key] = (time.monotonic(), software_register(_ctx(db, user, fresh)))
            for old in sorted(_software, key=lambda k: _software[k][0])[:-STORE_MAX]:
                _software.pop(old, None)
        out = dict(hit[1])   # a copy: the cached register is shared
    except PermissionError as e:
        _fail(e)
    out["took_ms"] = round((time.perf_counter() - t0) * 1000)
    return out
