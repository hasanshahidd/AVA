"""The one way every discovery source adds an API: same normalised base URL = same asset (whatever source made
it: spec upload, probe, gateway or other connector, code), routes merged, the source kept in
platform_properties.sources and listed in found_by (the same shape the connector sources use). Then the API
is classified. Nothing is scanned: a person starts scans."""
from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from grc.models import ITAsset

from .. import classify, service
from ..api_merge import found_by_labels
from ..runner import clean_deep

MAX_ROUTES = 5000           # per API; a bigger list is cut (kept: the most called / first found)
_READ = ("GET", "HEAD", "OPTIONS", "QUERY")


def _merge_routes(old: list, new: list) -> list:
    """Merge by path: methods unioned, calls summed, statuses summed, first/last seen widened."""
    by = {r["path"]: dict(r) for r in old or [] if isinstance(r, dict) and r.get("path")}
    for r in new or []:
        cur = by.get(r["path"])
        if cur is None:
            by[r["path"]] = dict(r)
            continue
        cur["methods"] = sorted(set(cur.get("methods") or []) | set(r.get("methods") or []))
        if r.get("calls") is not None:
            cur["calls"] = (cur.get("calls") or 0) + r["calls"]
        if r.get("statuses"):
            st = dict(cur.get("statuses") or {})
            for k, n in r["statuses"].items():
                st[k] = st.get(k, 0) + n
            cur["statuses"] = st
        for k, pick in (("first_seen", min), ("last_seen", max)):
            vals = [v for v in (cur.get(k), r.get(k)) if v]
            if vals:
                cur[k] = pick(vals)
        if r.get("query_params"):
            cur["query_params"] = sorted(set(cur.get("query_params") or []) | set(r["query_params"]))
    out = sorted(by.values(), key=lambda r: (-(r.get("calls") or 0), r["path"]))
    return out[:MAX_ROUTES]


def upsert_found_api(db: Session, tid: int, *, base_url: str, source: str, label: str, routes: list | None = None,
                     name: str | None = None, channel: str | None = None, detail: dict | None = None,
                     fill: dict | None = None, user=None) -> tuple:
    """(asset, created). base_url goes through the catalogue base-URL guard (raises CatalogueError).
    detail: what this source keeps about the API (no secrets, no values). fill: properties written only
    when the asset has none (owner, auth_type, notes ...)."""
    base_url, routes, name, label, detail, fill = clean_deep((base_url, routes, name, label, detail, fill))
    base = service.check_base_url(base_url)
    key = service.normalise_base_url(base)
    if not key:
        raise service.CatalogueError("The base URL must start with http:// or https:// and name a host.")
    host = urlsplit(key).hostname or ""
    asset = service.find_api_by_base_url(db, tid, key)
    created = asset is None
    now = datetime.utcnow()
    if created:
        asset = ITAsset(tenant_id=tid, name=(name or host)[:255], asset_type="api", platform_kind="api",
                        platform_properties={"base_url": key, "source": source, "internet_facing": False},
                        host_name=host[:255], internet_facing=False, description=f"API at {key}", status="active",
                        origin_source=f"api-{source}"[:30], last_seen_source=f"api-{source}"[:50], last_seen_at=now)
        db.add(asset)
        db.flush()
    props = dict(asset.platform_properties or {})
    if routes is not None:
        uploads = list(props.get("traffic_uploads") or [])
        digest = (detail or {}).get("file_sha256")
        if not (digest and digest in uploads):          # the same file twice never doubles the counts
            props["routes"] = _merge_routes(props.get("routes") or [], routes)
            if digest:
                props["traffic_uploads"] = (uploads + [digest])[-200:]
    if not props.get("spec_format"):          # a spec's own operation counts win
        ops = classify.route_operations(props.get("routes"))
        props["operation_count"] = len(ops)
        props["read_operations"] = sum(1 for o in ops if o["method"] in _READ)
        props["write_operations"] = sum(1 for o in ops if o["method"] not in _READ + ("ANY",))
    for k, v in (fill or {}).items():
        if v not in (None, "") and props.get(k) in (None, "", []):
            props[k] = v
    sources = dict(props.get("sources") or {})
    if not sources and props.get("source") in service.CATALOGUE_SOURCES:   # a spec upload / probe / code asset
        sources[props["source"]] = {"label": service.CATALOGUE_SOURCES[props["source"]]}
    sources[source] = {**(sources.get(source) or {}), "label": label, "seen_at": now.isoformat(),
                       **({"channel": channel} if channel else {}), **(detail or {})}
    props["sources"] = sources
    props["found_by"] = found_by_labels(sources)
    asset.platform_properties = props
    asset.last_seen_at, asset.last_seen_source = now, f"api-{source}"[:50]
    if (fill or {}).get("owner") and not asset.owner_name:
        asset.owner_name = str(fill["owner"])[:255]
    service.ensure_edge(db, tid, asset, service.find_host(db, tid, host), "runs_on", f"API discovery: {label}", user)
    classify.apply(db, asset)
    db.flush()
    return asset, created


def split_by_known_bases(db: Session, tid: int, found: dict) -> dict:
    """{origin: routes} -> {base_url: routes}: a route under the path of an API already catalogued on that origin
    (https://api.bank.test/v2 + /v2/accounts) joins that API, with the base path cut off; the rest stay on the
    origin. So a spec-uploaded API and the same API seen in traffic or code are one asset."""
    known: dict = {}
    for a in db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api").all():
        k = service.normalise_base_url((a.platform_properties or {}).get("base_url") or "")
        sp = urlsplit(k)
        if sp.path:
            known.setdefault(f"{sp.scheme}://{sp.netloc}", []).append(sp.path)
    out: dict = {}
    for o, routes in found.items():
        o = service.normalise_base_url(o) or o
        paths = sorted(known.get(o, []), key=len, reverse=True)
        for r in routes:
            base = next((b for b in paths if r["path"] == b or r["path"].startswith(b + "/")), "")
            out.setdefault(o + base, []).append({**r, "path": r["path"][len(base):] or "/"})
    return out


def add_many(db: Session, tid: int, found: dict, *, source: str, label: str, channel: str | None, user=None,
             detail: dict | None = None) -> dict:
    """found: {origin: [routes]} -> one upsert per API. Commits. {added, updated, skipped:[{base_url, reason}]}"""
    out = {"added": [], "updated": [], "skipped": []}
    for base, routes in split_by_known_bases(db, tid, found).items():
        try:
            with db.begin_nested():
                a, created = upsert_found_api(db, tid, base_url=base, source=source, label=label, routes=routes,
                                              channel=channel, detail=detail, user=user)
        except service.CatalogueError as e:
            out["skipped"].append({"base_url": base, "reason": str(e)})
            continue
        (out["added"] if created else out["updated"]).append({"id": a.id, "name": a.name, "base_url": base,
                                                               "operations": len(routes)})
    db.commit()
    return out
