"""Put one repository's code read into the API catalogue and the Vulnerability Register.

  * which API assets the code belongs to: a spec committed in the repo (its server URL = an API's normalised base
    URL, else that spec is added to the catalogue through service.create_api), an API already linked to the repo
    ("runs_in"), the API a person picked, or else an API whose name is the repo's / the service's own name;
  * each route found in code is checked against what is documented (the API's spec, the gateway's routes, specs
    in the repo). Undocumented routes = OWASP API9 findings; documented operations no repo implements = one info
    finding per API (only when that API has routes in code at all, so a framework we cannot read raises nothing);
  * outbound calls: plain http, TLS check off, no timeout, a response fed into eval/deserialisation = API10;
  * a "runs_in" relationship API -> repository.
A finding this repo's previous read wrote and this read did not is closed (other repos' findings untouched)."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from grc.models import AssetRelationship, ITAsset, Vulnerability
from grc.modules.pentest import api_scan_tools as tools

from .. import service
from ..models import ApiSpec
from ..runner import clean_deep
from ..spec_parser import SpecError, parse_spec
from .extract import key
from .models import ApiCodeRead

logger = logging.getLogger(__name__)

RUNS_IN = "runs_in"
TOOL = "code"
SOURCE = f"ai-pentest:api-{TOOL}"
API9 = tools.OWASP_API["API9"]
API10 = "API10:2023 Unsafe Consumption of APIs"
MAX_ROWS_PER_KIND = 200
_SENSITIVE = re.compile(r"admin|internal|debug|actuator|manage|private|test|dump|config|backup|metrics|swagger|graphiql",
                        re.I)
ISSUES = {   # issue -> (title, severity, CWE, what to do)
    "plain-http": ("Outbound API call over plain http", "medium", 319,
                   "Call the API over https and verify its certificate; data and any login on this call travel in clear."),
    "no-timeout": ("Outbound API call without a timeout", "low", 400,
                   "Set connect and read timeouts, so a slow or hanging third-party API cannot hold this service's "
                   "threads and take it down."),
    "unsafe-sink": ("Outbound API response used without validation", "high", 502,
                    "Parse the response as data (JSON) and validate it against the expected shape; never eval, "
                    "deserialise objects from, or render as HTML what another API returns."),
    "tls-verify-off": ("TLS certificate check switched off for outbound calls", "high", 295,
                       "Remove the switch and trust the partner's CA instead (add it to the trust store); with the "
                       "check off anyone on the network path can read and change the traffic."),
}


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def repo_url(asset: ITAsset) -> str | None:
    from grc.modules.pentest.service import _is_repo_url
    p = asset.platform_properties or {}
    for u in (asset.host_name, p.get("clone_url"), p.get("html_url"), p.get("repo_url"), p.get("url")):
        if u and _is_repo_url(str(u)):
            return str(u)
    return None


def _repo_names(repo: ITAsset, result: dict) -> set:
    url = repo_url(repo) or ""
    base = url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git") if url else ""
    return {n for n in map(_norm_name, [repo.name, base, *result.get("app_names", [])]) if n}


# ── which API assets ──────────────────────────────────────────────────────────────────────────

def _spec_assets(db, tid, repo, result, spec_texts, user) -> dict:
    """Committed specs the code serves -> API assets (matched by base URL, else added to the catalogue). A spec none
    of whose operations the code defines is a client spec (an API this repo calls): never linked or added, so a
    vendor's API never lands in the catalogue as the bank's own. Notes each spec's outcome."""
    linked = {}
    url = repo_url(repo) or repo.name
    for s in result["specs"]:
        if s.get("error") or s.get("format") == "graphql":
            continue
        if not s["base_urls"]:
            s["catalogue"] = "no server URL in the spec: compared with the code, not added to the catalogue"
            continue
        bp = urlsplit(s["base_urls"][0]).path
        if not any(op_in(r, s["operations"], bp) for r in result["routes"]):
            s["catalogue"] = "the code defines none of its operations (a spec of an API this repo calls?): not linked"
            continue
        a = service.find_api_by_base_url(db, tid, s["base_urls"][0])
        if a is None and s["file"] in spec_texts:
            try:
                a = service.create_api(db, tid, text=spec_texts[s["file"]], filename=s["file"].rsplit("/", 1)[-1],
                                       base_url=s["base_urls"][0], user=user)
                props = dict(a.platform_properties or {})
                props.update(source="code", source_url=f"{url} : {s['file']}"[:500])
                a.platform_properties = props
                db.commit()
                s["catalogue"] = "added to the catalogue"
            except (service.CatalogueError, SpecError) as e:
                db.rollback()
                s["catalogue"] = f"not added: {e}"[:200]
                continue
        if a is not None:
            s["api_asset_id"] = a.id
            s.setdefault("catalogue", "matches an API in the catalogue")
            linked[a.id] = a
    return linked


def _linked_assets(db, tid, repo, result, spec_texts, api_asset_id, user) -> dict:
    linked = _spec_assets(db, tid, repo, result, spec_texts, user)
    if api_asset_id:
        a, _ = service.get_api(db, tid, api_asset_id)
        if a is None:
            raise service.CatalogueError("The API to link was not found in the catalogue.")
        linked[a.id] = a
    for a in (db.query(ITAsset).join(AssetRelationship, AssetRelationship.source_asset_id == ITAsset.id)
              .filter(AssetRelationship.target_asset_id == repo.id, AssetRelationship.relationship_type == RUNS_IN,
                      ITAsset.tenant_id == tid, ITAsset.asset_type == "api").all()):
        linked[a.id] = a
    if not linked:     # last resort: an API named like the repo or the service
        names = _repo_names(repo, result)
        for a in db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api").all():
            if _norm_name(a.name) in names or _norm_name((a.platform_properties or {}).get("title")) in names:
                linked[a.id] = a
    return linked


# ── documented vs code ────────────────────────────────────────────────────────────────────────

def documented_ops(db, asset: ITAsset) -> list:
    """[{method, path, source}] the catalogue knows for this API: its spec and its gateway routes."""
    out = []
    spec = db.query(ApiSpec).filter(ApiSpec.asset_id == asset.id).first()
    if spec is not None and spec.spec_format != "graphql":
        try:
            out += [{**o, "source": "spec"} for o in parse_spec(spec.document, "")["operations"]]
        except SpecError:
            pass
    from .. import classify
    return out + [{"method": o["method"], "path": o["path"], "source": "gateway"}
                  for o in classify.route_operations((asset.platform_properties or {}).get("routes"))]


def _segments(k: str) -> list:
    return [s for s in k.split("/") if s]


def path_matches(code_path: str, doc_path: str, base_path: str = "") -> bool:
    """Same route: equal keys, or equal once the API's base path is taken off the code path, or one is the other
    with a gateway/context prefix in front (segment-aligned, at least two segments to avoid matching "/{}")."""
    c, d = key(code_path), key(doc_path)
    b = key(base_path) if base_path and base_path != "/" else ""
    if c == d or (b and (c == b + d or c[len(b):] == d and c.startswith(b + "/"))):
        return True
    cs, ds = _segments(c), _segments(d)
    short, long_ = (cs, ds) if len(cs) <= len(ds) else (ds, cs)
    return len(short) >= 2 and long_[-len(short):] == short


def method_ok(a: str, b: str) -> bool:
    return a == b or "ANY" in (a, b)


def op_in(route: dict, ops: list, base_path: str = "") -> bool:
    return any(method_ok(route["method"], o["method"]) and path_matches(route["path"], o["path"], base_path) for o in ops)


def base_path(asset: ITAsset) -> str:
    return urlsplit((asset.platform_properties or {}).get("base_url") or "").path


def _area(file: str) -> str:
    return file.split("/", 1)[0] if "/" in file else ""


def _assign(routes, linked, docs, repo_doc) -> None:
    """Stamp each route with its API asset and whether it is documented anywhere. A documented route belongs to
    the API that documents it; an undocumented one to the API whose routes live in the same top folder of the repo
    (one service of a monorepo), or to the only linked API when no route matched any. Else to none (repo level)."""
    for r in routes:
        r["api_asset_id"] = next((aid for aid, a in linked.items() if op_in(r, docs[aid], base_path(a))), None)
        r["documented"] = r["api_asset_id"] is not None or op_in(r, repo_doc)
    areas: dict = {}
    for r in routes:
        if r["api_asset_id"] is not None:
            areas.setdefault(_area(r["file"]), set()).add(r["api_asset_id"])
    only = next(iter(linked)) if len(linked) == 1 and not areas else None
    for r in routes:
        if r["api_asset_id"] is None:
            near = areas.get(_area(r["file"])) or set()
            r["api_asset_id"] = next(iter(near)) if len(near) == 1 else only


# ── findings ──────────────────────────────────────────────────────────────────────────────────

def _route_rows(repo, repo_target, routes, linked) -> dict:
    rows: dict = {}
    loose = [r for r in routes if not r["documented"] and r["api_asset_id"] is None]
    for r in [r for r in routes if not r["documented"] and r["api_asset_id"] is not None][:MAX_ROWS_PER_KIND]:
        a = linked[r["api_asset_id"]]
        base = (a.platform_properties or {}).get("base_url") or ""
        where = f"{r['file']}:{r['line']}"
        rows.setdefault(a.id, []).append(tools._row(
            a.id, base, TOOL, f"API route in code but in no spec or gateway: {r['method']} {r['path']}",
            "medium" if _SENSITIVE.search(r["path"]) else "low", url=None, cwe=1059, category=API9,
            key=f"{repo.id}|{r['method']} {key(r['path'])}", component=where,
            evidence=f"{r['method']} {r['path']} is defined at {where} in {repo_target} ({r['framework']}"
                     f"{', auth: ' + r['auth'] if r.get('auth') else ', no auth check visible on the route'}); "
                     f"the API's spec and gateway do not list it.",
            description="A route the code serves that no spec or gateway lists is a shadow API: it is not reviewed, "
                        "scanned or monitored with the rest of the API (improper inventory).",
            solution="Add the route to the API's spec (and the gateway), or remove it from the code if it is not "
                     "meant to be served."))
    if loose:
        sample = "\n".join(f"{r['method']} {r['path']}  ({r['file']}:{r['line']})" for r in loose[:80])
        rows.setdefault(repo.id, []).append(tools._row(
            repo.id, repo_target, TOOL, f"API routes in code that no spec or gateway lists ({len(loose)})",
            "medium", url=None, cwe=1059, category=API9, key="shadow-routes",
            evidence=sample + ("\n…" if len(loose) > 80 else ""),
            description="The code defines these routes, and no API in the catalogue (spec upload, spec found on a "
                        "web asset, gateway) nor any spec in the repository documents them.",
            solution="Add the API to the catalogue (upload its spec) or link the repository to its API, then "
                     "document the missing routes."))
    return rows


def _missing_rows(db, tid, repo, linked, routes, docs) -> dict:
    """Per API with routes in code: documented operations that no linked repository's code serves (info)."""
    rows = {}
    for aid, a in linked.items():
        in_code = [r for r in routes if r.get("api_asset_id") == aid]
        for other in _other_reads(db, tid, repo.id, aid):
            in_code += [r for r in other if r.get("api_asset_id") == aid]
        if not in_code or not docs[aid]:
            continue
        bp = base_path(a)
        missing = [o for o in docs[aid] if not any(method_ok(r["method"], o["method"]) and
                                                   path_matches(r["path"], o["path"], bp) for r in in_code)]
        if not missing:
            continue
        base = (a.platform_properties or {}).get("base_url") or ""
        rows.setdefault(aid, []).append(tools._row(
            aid, base, TOOL, f"Documented API operations not found in code ({len(missing)})", "info", url=None,
            cwe=1059, category=API9, key="documented-not-in-code",
            evidence="\n".join(f"{o['method']} {o['path']}  ({o['source']})" for o in missing[:80]),
            description="The spec or gateway lists these operations, but no repository linked to this API defines "
                        "them: an old version still published, a route served by another service, or code we could "
                        "not read (built at run time).",
            solution="Remove retired operations from the spec and the gateway; link the repository that serves the "
                     "rest."))
    return rows


def _other_reads(db, tid, repo_id, api_id) -> list:
    """Routes from the last read of every OTHER repository linked to this API."""
    ids = [r[0] for r in db.query(AssetRelationship.target_asset_id).filter(
        AssetRelationship.source_asset_id == api_id, AssetRelationship.relationship_type == RUNS_IN,
        AssetRelationship.target_asset_id != repo_id).all()]
    out = []
    for row in db.query(ApiCodeRead).filter(ApiCodeRead.tenant_id == tid, ApiCodeRead.asset_id.in_(ids or [-1])).all():
        try:
            out.append((json.loads(row.result or "{}") or {}).get("routes") or [])
        except ValueError:
            continue
    return out


def _outbound_rows(repo, repo_target, result) -> list:
    rows, per = [], {}
    items = [(o, i) for o in result["outbound"] for i in o["issues"] if i != "tls-verify-off"] + \
            [({"file": u["file"], "line": u["line"], "url": None, "client": u["detail"]}, u["issue"]) for u in result["unsafe"]]
    for o, issue in items:
        if per.get(issue, 0) >= MAX_ROWS_PER_KIND:
            continue
        per[issue] = per.get(issue, 0) + 1
        title, sev, cwe, fix = ISSUES[issue]
        where = f"{o['file']}:{o['line']}"
        what = f"{o['client']} call to {o['url']}" if o.get("url") else (o["client"] if issue == "tls-verify-off"
                                                                       else f"{o['client']} call")
        rows.append(tools._row(repo.id, repo_target, TOOL, f"{title} ({where})", sev, url=o.get("url"), cwe=cwe,
                               category=API10, key=f"{issue}|{where}", component=where,
                               evidence=f"{what} at {where}.", solution=fix,
                               description="Found by reading the repository's code (no traffic was sent)."))
    return rows


def _close_stale(db, tid, prev: set, now: set) -> int:
    stale = prev - now
    if not stale:
        return 0
    from grc.modules.pentest.service import _CLOSED_STATUSES
    t = datetime.utcnow()
    n = 0
    for v in db.query(Vulnerability).filter(Vulnerability.tenant_id == tid, Vulnerability.vuln_id.in_(stale)).all():
        if v.status in _CLOSED_STATUSES:
            continue
        v.status, v.scanner_status, v.closed_at, v.resolved_at = "auto_closed_fixed", "not-detected", t, t
        v.closed_by = "API_CODE_READ"
        v.closure_evidence = {"basis": "code_read_not_detected", "closed_at": t.isoformat() + "Z"}
        n += 1
    db.commit()
    return n


def _link(db, tid, api: ITAsset, repo: ITAsset, user) -> None:
    service.ensure_edge(db, tid, api, repo, RUNS_IN, "API list from the code", user)
    p = api.platform_properties or {}
    if "Code" not in (p.get("found_by") or []):   # the API list's "found by" / input type shows the code too
        api.platform_properties = {**p, "found_by": sorted({*(p.get("found_by") or []), "Code"})}


# ── the whole step ────────────────────────────────────────────────────────────────────────────

def apply_read(db: Session, tid: int, repo: ITAsset, row: ApiCodeRead, result: dict, spec_texts: dict, *,
               api_asset_id: int | None = None, user=None) -> dict:
    """Catalogue + register for one finished read; stores the result on `row`. Returns counts."""
    from grc.modules.pentest import service as svc
    result, spec_texts = clean_deep(result), clean_deep(spec_texts)
    linked = _linked_assets(db, tid, repo, result, spec_texts, api_asset_id, user)
    docs = {aid: documented_ops(db, a) for aid, a in linked.items()}
    repo_doc = [o for s in result["specs"] if not s.get("error") and s.get("format") != "graphql"
                and not s.get("api_asset_id") for o in s["operations"]]
    routes = result["routes"]
    _assign(routes, linked, docs, repo_doc)
    hosts = {}
    for a in db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api").all():
        h = urlsplit((a.platform_properties or {}).get("base_url") or "").netloc.lower()
        if h:
            hosts.setdefault(h, (a.id, a.name))
    for o in result["outbound"]:            # a call to an API we already catalogue
        hit = hosts.get(o.get("host") or "")
        o["api_asset_id"], o["api_name"] = hit if hit else (None, None)
        if hit:
            o["kind"] = "internal"
    target = repo_url(repo) or repo.name
    by_asset = _route_rows(repo, target, routes, linked)
    for aid, rs in _missing_rows(db, tid, repo, linked, routes, docs).items():
        by_asset.setdefault(aid, []).extend(rs)
    by_asset.setdefault(repo.id, []).extend(_outbound_rows(repo, target, result))
    now = set()
    for aid, rs in by_asset.items():
        if rs:
            svc._write_rows(db, tid, aid, svc._dedup_findings(rs))
            now |= {r["vid"] for r in rs}
    prev = set(json.loads(row.finding_vids or "[]"))
    closed = _close_stale(db, tid, prev, now)
    for aid, a in linked.items():
        if any(r.get("api_asset_id") == aid for r in routes) or any(s.get("api_asset_id") == aid for s in result["specs"]):
            _link(db, tid, a, repo, user)
    result["linked_apis"] = [{"id": a.id, "name": a.name, "base_url": (a.platform_properties or {}).get("base_url")}
                             for a in linked.values()]
    row.result = json.dumps(result, default=str)
    row.finding_vids = json.dumps(sorted(now))
    db.commit()
    return {"routes": len(routes), "undocumented": sum(1 for r in routes if not r["documented"]),
            "outbound": len(result["outbound"]), "findings": len(now), "closed": closed, "apis": len(linked)}
