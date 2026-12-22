"""Bank API categories: business domain, consumer channel, exposure and data sensitivity of every API and
operation, by rules over the words of paths, tags, operationIds, summaries, names, host names and the source
that found the API. The lists live in api_categories.yaml (a bank adds its own via API_CATEGORIES_EXTRA).

Stored on the API asset as platform_properties.classification:
  auto     what the rules said, with a confidence (0-1) and the why (which rule matched)
  manual   what a person chose (per field); a later sync recomputes auto and never touches manual
  applied  the asset fields this module wrote (business_function, data_classification, ...), so it only
           ever changes a field it wrote itself or one nobody set
The effective category = auto overlaid with manual. Risk: the domain, sensitivity and exposure are written
to the asset's existing risk inputs (business_function, data_classification, regulated_data_type,
internet_facing, is_customer_facing) and the existing criticality score is recomputed, which feeds the
findings' composite priority. No new scoring engine."""
from __future__ import annotations

import ipaddress
import json
import os
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml

CATEGORIES_FILE = Path(__file__).with_name("api_categories.yaml")
FIELDS = ("domain", "channels", "exposure", "sensitivity")
EXPOSURES = ("internet", "partner", "internal", "unknown")
_MAX_WHY = 8
_PRIVATE_SUFFIX = (".local", ".internal", ".corp", ".lan", ".intra", ".intranet", ".localdomain", ".home.arpa")


def words(text) -> list:
    """'GET /v2/fundTransfer/{id}?x' -> ['get', 'v2', 'fund', 'transfer', 'id', 'x']"""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text or ""))
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return [w for w in re.split(r"[^a-z0-9]+", s.lower()) if w]


def _norm_kws(kws) -> list:
    return [" ".join(words(k)) for k in kws or [] if words(k)]


def _load(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache(maxsize=1)
def categories() -> dict:
    """The category lists: the shipped file, then the bank's own (API_CATEGORIES_EXTRA) merged over it."""
    data = _load(CATEGORIES_FILE)
    extra = os.getenv("API_CATEGORIES_EXTRA")
    if extra and os.path.isfile(extra):
        more = _load(extra)
        for key in ("domains", "channels", "sensitivity"):
            data[key] = {**(data.get(key) or {}), **(more.get(key) or {})}
        for key in ("outbound_hosts", "ignore_hosts"):
            data[key] = list(data.get(key) or []) + list(more.get(key) or [])
    for key in ("domains", "channels", "sensitivity"):
        for v in (data.get(key) or {}).values():
            v["_kws"] = _norm_kws(v.get("keywords"))
    return data


def public_lists() -> dict:
    c = categories()
    pick = lambda d: [{"key": k, "label": v.get("label") or k} for k, v in (c.get(d) or {}).items()]  # noqa: E731
    return {"domains": pick("domains"), "channels": pick("channels"), "sensitivity": pick("sensitivity"),
            "exposures": [{"key": "internet", "label": "Internet"}, {"key": "partner", "label": "Partner only"},
                          {"key": "internal", "label": "Internal"}, {"key": "unknown", "label": "Not known"}]}


def _hits(kws: list, toks: list) -> list:
    """Keywords (already normalised) found as whole words in toks; 'fund transfer' also matches 'fundtransfer'."""
    if not toks:
        return []
    joined, tokset = f" {' '.join(toks)} ", set(toks)
    return [k for k in kws if f" {k} " in joined or (" " in k and k.replace(" ", "") in tokset)]


def _best(table: dict, toks: list) -> dict:
    """{key: [matched keywords]} for every entry of a category table that matches."""
    out = {}
    for key, v in table.items():
        h = _hits(v.get("_kws") or [], toks)
        if h:
            out[key] = h
    return out


# ── operations from a spec document or from a source's routes ──────────────────────────────────

def _deref(doc: dict, node, depth=0):
    if isinstance(node, dict) and isinstance(node.get("$ref"), str) and node["$ref"].startswith("#/") and depth < 4:
        cur = doc
        for part in node["$ref"][2:].split("/"):
            cur = cur.get(part) if isinstance(cur, dict) else None
        return _deref(doc, cur, depth + 1)
    return node


def _field_names(doc: dict, node, out: set, depth=0, seen=None) -> None:
    """Every property / parameter name under node (schemas resolved through local $refs, bounded)."""
    seen = set() if seen is None else seen
    if depth > 6 or len(out) > 400:
        return
    if isinstance(node, dict) and isinstance(node.get("$ref"), str):
        if node["$ref"] in seen:
            return
        seen.add(node["$ref"])
        node = _deref(doc, node)
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "properties" and isinstance(v, dict):
                out.update(str(p) for p in v)
            if k == "parameters" and isinstance(v, list):
                for p in v:
                    p = _deref(doc, p)
                    if isinstance(p, dict) and p.get("name"):
                        out.add(str(p["name"]))
            if isinstance(v, (dict, list)) and k not in ("example", "examples"):
                _field_names(doc, v, out, depth + 1, seen)
    elif isinstance(node, list):
        for v in node:
            _field_names(doc, v, out, depth + 1, seen)


_HTTP = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def spec_operations(doc) -> list:
    """[{method, path, tags, operation_id, summary, fields}] from an OpenAPI dict or GraphQL SDL text."""
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except ValueError:
            from .spec_parser import SpecError, parse_spec
            try:
                return [{"method": o["method"], "path": o["path"], "tags": [], "operation_id": o["path"],
                         "summary": "", "fields": []} for o in parse_spec(doc, "x.graphql")["operations"]]
            except SpecError:
                return []
    ops = []
    for path, item in ((doc or {}).get("paths") or {}).items() if isinstance(doc, dict) else []:
        if not isinstance(item, dict):
            continue
        shared: set = set()
        _field_names(doc, {"parameters": item.get("parameters") or []}, shared)
        for m, op in item.items():
            if m.lower() not in _HTTP or not isinstance(op, dict):
                continue
            names = set(shared)
            _field_names(doc, op, names)
            ops.append({"method": m.upper(), "path": path, "tags": [str(t) for t in op.get("tags") or []],
                        "operation_id": str(op.get("operationId") or ""),
                        "summary": f"{op.get('summary') or ''} {op.get('description') or ''}"[:400],
                        "fields": sorted(names)[:200]})
    return ops


def route_operations(routes) -> list:
    out = []
    for r in routes or []:
        if not isinstance(r, dict) or not r.get("path"):
            continue
        for m in r.get("methods") or ["ANY"]:
            out.append({"method": str(m).upper(), "path": str(r["path"]), "tags": [], "operation_id": "",
                        "summary": "", "fields": [str(q) for q in r.get("query_params") or []]})
    return out


def classify_operation(op: dict) -> dict:
    c = categories()
    toks = words(op["path"]) + words(op.get("operation_id")) + words(op.get("summary"))
    for t in op.get("tags") or []:
        toks += words(t)
    doms = _best(c["domains"], toks)
    domain = max(doms, key=lambda k: len(doms[k])) if doms else "other"
    sens_toks = words(op["path"]) + [w for f in op.get("fields") or [] for w in words(f) + ["".join(words(f))]]
    sens = _best(c["sensitivity"], sens_toks)
    return {"method": op["method"], "path": op["path"], "domain": domain, "domain_words": doms.get(domain, []),
            "sensitivity": sorted(sens) or ["none"], "sensitivity_words": {k: v[:3] for k, v in sens.items()}}


# ── one API ──────────────────────────────────────────────────────────────────────────────────

def _host_kind(host: str) -> str | None:
    """'private' for an address / name only reachable inside the bank, else None."""
    h = (host or "").lower().strip("[]")
    try:
        ip = ipaddress.ip_address(h)
        return "private" if ip.is_private else None
    except ValueError:
        pass
    if h and ("." not in h or h.endswith(_PRIVATE_SUFFIX)):
        return "private"
    return None


def _source_channels(props: dict) -> dict:
    """{channel: why} from sources that know the channel (a mobile app file, a web front-end, a HAR)."""
    out = {}
    for key, s in (props.get("sources") or {}).items():
        ch = (s or {}).get("channel") if isinstance(s, dict) else None
        if ch:
            out.setdefault(ch, f"found by {s.get('label') or key}")
    return out


def classify_api(name: str, props: dict, ops: list, internet_facing: bool = False) -> dict:
    """The auto classification of one API: {domain, channels, exposure, sensitivity, confidence, why, operations}."""
    c = categories()
    base = props.get("base_url") or ""
    sp = urlsplit(base)
    host = (sp.hostname or "").lower()
    why: list = []
    score: dict = {}

    # domain: API-level names (weight 3 each) + the share of operations in each domain (up to 6)
    for label, text in (("name", name), ("title", props.get("title")), ("host", host.split(".")[0] if host else ""),
                        ("base path", sp.path)):
        for d, kws in _best(c["domains"], words(text)).items():
            score[d] = score.get(d, 0) + 3
            why.append(f"{label} '{text}' has '{kws[0]}' ({c['domains'][d].get('label', d)})")
    per_op = [classify_operation(o) for o in ops]
    counted = {}
    for o in per_op:
        if o["domain"] != "other":
            counted[o["domain"]] = counted.get(o["domain"], 0) + 1
    for d, n in sorted(counted.items(), key=lambda x: -x[1]):
        score[d] = score.get(d, 0) + 6 * n / max(1, len(per_op))
        ex = next(o for o in per_op if o["domain"] == d)
        why.append(f"{n} of {len(per_op)} operations are {c['domains'][d].get('label', d)} "
                   f"(e.g. {ex['method']} {ex['path']}: '{ex['domain_words'][0]}')")
    if score:
        domain = max(score, key=score.get)
        confidence = round(score[domain] / sum(score.values()) * min(1.0, score[domain] / 6), 2)
    else:
        domain, confidence = "other", 0.0
        why.append("no domain word in the name, host, path or operations")

    # channels: what the source knows, then words of host / base path / name / gateway
    chans = _source_channels(props)
    for ch, reason in chans.items():
        why.append(f"channel {c['channels'].get(ch, {}).get('label', ch)}: {reason}")
    ch_toks = words(host) + words(sp.path) + words(name) + words(props.get("title")) + words(props.get("gateway"))
    for ch, kws in _best(c["channels"], ch_toks).items():
        if ch not in chans:
            chans[ch] = kws[0]
            why.append(f"channel {c['channels'][ch].get('label', ch)}: '{kws[0]}' in host, path or name")
    if host and any(host == o or host.endswith("." + o) or o in host for o in c.get("outbound_hosts") or []):
        chans.setdefault("outbound", "host")
        why.append(f"channel outbound: {host} belongs to another organisation (outbound_hosts)")
    private = _host_kind(host) == "private"
    if not chans and private:
        chans["internal"] = "private host"
        why.append(f"channel internal: {host} is a private address or internal name")

    # exposure
    if internet_facing:
        exposure, reason = "internet", "marked internet-facing"
    elif private:
        exposure, reason = "internal", f"{host} is a private address or internal name"
    elif {"mobile", "web"} & set(chans):
        exposure, reason = "internet", "used by the mobile app or web banking"
    elif "partner" in chans:
        exposure, reason = "partner", "partner channel"
    elif {"internal", "branch", "atm_pos"} & set(chans):
        exposure, reason = "internal", "internal, branch or ATM/POS channel"
    else:
        exposure, reason = "unknown", "no exposure evidence"
    why.append(f"exposure {exposure}: {reason}")

    # sensitivity: union over operations (path, parameter and field names)
    sens: dict = {}
    for o in per_op:
        for k, kws in o["sensitivity_words"].items():
            if k not in sens:
                sens[k] = f"'{kws[0]}' in {o['method']} {o['path']}"
    for k, reason in sens.items():
        why.append(f"sensitivity {c['sensitivity'][k].get('label', k)}: {reason}")
    return {"domain": domain, "channels": sorted(chans), "exposure": exposure, "sensitivity": sorted(sens) or ["none"],
            "confidence": confidence, "why": why[:_MAX_WHY] + ([f"... {len(why) - _MAX_WHY} more"] if len(why) > _MAX_WHY else []),
            "operations": counted, "operation_count": len(per_op)}


def effective(props: dict) -> dict:
    cl = props.get("classification") or {}
    auto, manual = dict(cl.get("auto") or {}), cl.get("manual") or {}
    out = {**auto, **{k: v for k, v in manual.items() if k in FIELDS}}
    out["manual_fields"] = sorted(k for k in manual if k in FIELDS)
    out["manual_by"], out["manual_at"] = cl.get("manual_by"), cl.get("manual_at")
    return out


# ── write to the asset ───────────────────────────────────────────────────────────────────────

def _ops_for(db, asset) -> list:
    from .models import ApiSpec
    spec = db.query(ApiSpec).filter(ApiSpec.asset_id == asset.id).first()
    ops = spec_operations(spec.document) if spec is not None else []
    props = asset.platform_properties or {}
    if not ops:
        ops = route_operations(props.get("routes"))
    return ops


def _set(asset, applied: dict, field: str, value, empty=(None, "", "none")) -> None:
    """Write field only if nobody set it (empty) or this module wrote the current value."""
    cur = getattr(asset, field, None)
    if value is None or cur == value:
        return
    if cur in empty or (field in applied and applied[field] == cur):
        setattr(asset, field, value)
        applied[field] = value


def apply(db, asset) -> dict:
    """Recompute the auto classification of one API asset (manual choices kept), write the risk inputs and
    recompute the asset's criticality. Does not commit."""
    from grc.services.asset_criticality import recompute_for_asset
    props = dict(asset.platform_properties or {})
    ops = _ops_for(db, asset)
    cl = dict(props.get("classification") or {})
    # internet-facing set by a person or another source (not by this module) is exposure evidence
    flag = bool(asset.internet_facing) and not (cl.get("applied") or {}).get("internet_facing")
    cl["auto"] = classify_api(asset.name, props, ops, internet_facing=flag)
    props["classification"] = cl
    eff = effective(props)
    applied = dict(cl.get("applied") or {})
    c = categories()
    dom = c["domains"].get(eff.get("domain")) or {}
    _set(asset, applied, "business_function", dom.get("business_function"))
    sens = set(eff.get("sensitivity") or []) - {"none"}
    dc = "restricted" if sens & {"financial", "credentials"} else "confidential" if "pii" in sens else None
    _set(asset, applied, "data_classification", dc)
    reg = ["pci" if eff.get("domain") == "cards" else "financial"] if "financial" in sens else []
    reg += ["pii"] if "pii" in sens else []
    _set(asset, applied, "regulated_data_type", reg[0] if len(reg) == 1 else ("multiple" if reg else None))
    exposure = eff.get("exposure")
    if exposure == "internet" and not asset.internet_facing:
        asset.internet_facing = asset.is_internet_facing = True
        applied["internet_facing"] = True
    elif exposure in ("internal", "partner") and applied.get("internet_facing") and asset.internet_facing:
        asset.internet_facing = asset.is_internet_facing = False     # only undo what this module set
        applied.pop("internet_facing")
    if {"mobile", "web"} & set(eff.get("channels") or []) and not asset.is_customer_facing:
        asset.is_customer_facing = True
        applied["is_customer_facing"] = True
    cl["applied"] = applied
    props["classification"] = cl
    props["internet_facing"] = bool(asset.internet_facing)
    if props != (asset.platform_properties or {}):
        asset.platform_properties = props      # new dict: the JSON change is detected; unchanged = no UPDATE
    before = (asset.criticality, asset.criticality_score, bool(asset.internet_facing))
    recompute_for_asset(asset)
    if (asset.criticality, asset.criticality_score, bool(asset.internet_facing)) != before:
        _reprioritise(db, asset)
    return eff


MAX_REPRIORITISE = 500


def _reprioritise(db, asset) -> None:
    """The asset's risk inputs changed: recompute its open findings' composite priority with the register's
    own function (enrichment_service.recompute_composite_priority, no external calls)."""
    import logging
    from grc.models import Vulnerability, VulnerabilityAssetLink
    from grc.modules.vuln_management.enrichment.enrichment_service import recompute_composite_priority
    try:
        db.flush()
        vulns = (db.query(Vulnerability).join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
                 .filter(VulnerabilityAssetLink.asset_id == asset.id, Vulnerability.tenant_id == asset.tenant_id,
                         Vulnerability.status.in_(("open", "in_progress", "reopened")))
                 .limit(MAX_REPRIORITISE).all())
        for v in vulns:
            recompute_composite_priority(v, db)
    except Exception:  # noqa: BLE001 - a priority refresh must never block classifying the API
        logging.getLogger(__name__).exception("API %s: finding priorities not recomputed", asset.id)


def set_manual(db, asset, values: dict, user=None) -> dict:
    """A person's choice per field (None = back to automatic). Kept across every later sync."""
    props = dict(asset.platform_properties or {})
    cl = dict(props.get("classification") or {})
    manual = dict(cl.get("manual") or {})
    lists = public_lists()
    allowed = {"domain": {d["key"] for d in lists["domains"]}, "channels": {d["key"] for d in lists["channels"]},
               "exposure": set(EXPOSURES), "sensitivity": {d["key"] for d in lists["sensitivity"]} | {"none"}}
    for k, v in values.items():
        if k not in FIELDS:
            continue
        if v is None:
            manual.pop(k, None)
            continue
        vals = v if isinstance(v, list) else [v]
        bad = [x for x in vals if x not in allowed[k]]
        if bad or (k in ("domain", "exposure") and isinstance(v, list)):
            raise ValueError(f"Unknown {k}: {', '.join(map(str, bad or [v]))}")
        manual[k] = sorted(set(vals)) if k in ("channels", "sensitivity") else v
    cl["manual"] = manual
    cl["manual_by"] = getattr(user, "email", None) if manual else None
    cl["manual_at"] = datetime.utcnow().isoformat() if manual else None
    props["classification"] = cl
    asset.platform_properties = props
    return apply(db, asset)


def _fingerprint(asset, spec_stamp) -> str:
    """What the auto classification depends on, so an unchanged API is not re-read (its spec can be MBs)."""
    import hashlib
    p = asset.platform_properties or {}
    src = sorted((k, (v or {}).get("channel")) for k, v in (p.get("sources") or {}).items() if isinstance(v, dict))
    key = [asset.name, p.get("base_url"), p.get("title"), p.get("gateway"), src, len(p.get("routes") or []),
           json.dumps(p.get("routes") or [], sort_keys=True, default=str)[:200000], str(spec_stamp),
           bool(asset.internet_facing), (p.get("classification") or {}).get("manual"), _cats_version()]
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:32]


@lru_cache(maxsize=1)
def _cats_version() -> str:  # the lists are read once per process
    import hashlib
    return hashlib.sha256(json.dumps(categories(), sort_keys=True, default=str).encode()).hexdigest()[:12]


def ensure_all(db, tid: int) -> list:
    """Classify every API asset of the tenant whose inputs changed since the last time (any source)."""
    from grc.models import ITAsset
    from .models import ApiSpec
    apis = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api").all()
    stamps = dict(db.query(ApiSpec.asset_id, ApiSpec.updated_at).filter(ApiSpec.asset_id.in_([a.id for a in apis]))) if apis else {}
    out = []
    for a in apis:
        fp = _fingerprint(a, stamps.get(a.id))
        if (a.platform_properties or {}).get("classification", {}).get("fp") == fp:
            out.append((a, effective(a.platform_properties)))
            continue
        eff = apply(db, a)
        props = dict(a.platform_properties)
        props["classification"] = {**props["classification"], "fp": _fingerprint(a, stamps.get(a.id))}
        a.platform_properties = props
        out.append((a, eff))
    db.commit()
    return out


def operations_view(db, asset) -> list:
    return [classify_operation(o) for o in _ops_for(db, asset)][:2000]


def bank_map(db, tid: int) -> dict:
    """The bank API map: channels -> gateway -> domains, each with its API ids, API count and open findings."""
    from .service import _open_findings, found_by
    rows = ensure_all(db, tid)
    findings = _open_findings(db, tid, [a.id for a, _ in rows])
    c, apis = categories(), []
    for a, eff in rows:
        p = a.platform_properties or {}
        apis.append({"id": a.id, "name": a.name, "base_url": p.get("base_url"), "gateway": p.get("gateway"),
                     "found_by": found_by(p),
                     "open_findings": len(findings.get(a.id, [])),
                     **{k: eff.get(k) for k in ("domain", "channels", "exposure", "sensitivity", "confidence", "why",
                                                "manual_fields", "manual_by", "manual_at")}})

    def group(table: dict, key_of) -> list:
        out = []
        for k, v in list(table.items()) + [("unknown", {"label": "Not known"})]:
            ids = [x["id"] for x in apis if k in key_of(x)]
            if ids or k != "unknown":
                out.append({"key": k, "label": v.get("label") or k, "api_ids": ids, "count": len(ids),
                            "open_findings": sum(x["open_findings"] for x in apis if x["id"] in ids)})
        return out

    gw = [x for x in apis if x["gateway"]]
    return {"channels": group(c["channels"], lambda x: x["channels"] or ["unknown"]),
            "domains": group(c["domains"], lambda x: [x["domain"]]),
            "exposures": group({e["key"]: e for e in public_lists()["exposures"] if e["key"] != "unknown"},
                               lambda x: [x["exposure"]]),
            "gateway": {"count": len(gw), "names": sorted({x["gateway"] for x in gw}), "api_ids": [x["id"] for x in gw],
                        "open_findings": sum(x["open_findings"] for x in gw)},
            "apis": apis}
