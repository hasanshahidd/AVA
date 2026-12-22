"""API catalogue: one IT asset per API (asset_type "api", platform_kind "api"), its spec in grc_api_specs,
an "api runs_on host" relationship, and a probe that looks for a published spec on known web assets."""
from __future__ import annotations

import ipaddress
import json
import re
import logging
import socket
import time
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from grc.crypto import encrypt_secret
from grc.models import AssetRelationship, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.connectors import url_guard
from grc.modules.pentest import api_scan_tools as tools

from .api_merge import normalise_base_url  # noqa: F401 - callers use service.normalise_base_url
from .models import ApiSpec
from .spec_parser import MAX_SPEC_BYTES, SAFE_METHODS, SPEC_PATHS, SpecError, parse_spec
from .summary import still_open

logger = logging.getLogger(__name__)

PROBE_PATHS = SPEC_PATHS       # spec_parser: the one API vocabulary
_WEB_TYPES = ("web", "website", "url", "webapp", "web_application", "application")
BURST_MIN, BURST_DEFAULT, BURST_MAX = 5, 20, 50   # same caps as container/ava_api_checks.py


class CatalogueError(ValueError):
    """Shown to the user as-is (HTTP 4xx)."""


_resolve = socket.getaddrinfo   # tests swap this for a fake resolver


def _addresses(host: str) -> list:
    """Every address the host name means: literal IPs, legacy IPv4 forms (127.1, 2130706433, 0x7f.1)
    and DNS. Raises socket.gaierror / OSError when it does not resolve."""
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    if re.fullmatch(r"[0-9a-fA-FxX.]+", host):      # inet_aton accepts the short/decimal/hex IPv4 forms
        try:
            return [ipaddress.ip_address(socket.inet_aton(host))]
        except OSError:
            pass
    return [ipaddress.ip_address(i[4][0].split("%")[0]) for i in _resolve(host, None)]


def _own_addresses() -> set:
    try:
        return {ipaddress.ip_address(a) for a in socket.gethostbyname_ex(socket.gethostname())[2]}
    except (OSError, ValueError):
        return set()


def check_base_url(url: str) -> str:
    """http(s) URL whose host resolves only to addresses the scanner may call: never loopback, link-local,
    unspecified, multicast, a cloud metadata address or this box itself (the tools run with host
    networking and the probe runs in the backend). Run at create time AND right before each scan (DNS can
    change); a scan then pins the checked address (pin_base_url) so a later DNS answer cannot move it."""
    return _checked(url)[0]


def pin_base_url(url: str) -> tuple:
    """(checked URL, (host, ip) every call of this scan / probe must go to), or (URL, None) for a literal IP
    host. Resolved ONCE: the tools get `--add-host host:ip`, the backend's own calls go through pinned()."""
    u, host, addrs = _checked(url)
    if re.fullmatch(r"[0-9a-fA-FxX.:]+", host):         # a literal address: nothing to rebind
        return u, None
    ips = [url_guard._unwrap(a) for a in addrs]
    ip = next((a for a in ips if a.version == 4), ips[0])     # IPv4 when the host has both (older docker)
    return u, (host, str(ip))


def add_host_arg(pin) -> str:
    """docker --add-host value for a pin: host:1.2.3.4, or host:[2001:db8::1] (newer docker splits v6 on ':')."""
    host, ip = pin
    return f"{host}:[{ip}]" if ":" in ip else f"{host}:{ip}"


def pinned(url: str, pin) -> tuple:
    """(url, extra headers, httpx extensions) that send a backend request for the pinned host to the pinned
    address, with the real Host header and TLS SNI; unchanged for no pin or another host."""
    sp = urlsplit(url)
    if not pin or (sp.hostname or "").lower() != pin[0]:
        return url, {}, {}
    host, ip = pin
    port = f":{sp.port}" if sp.port else ""
    netloc = (f"[{ip}]" if ":" in ip else ip) + port
    return sp._replace(netloc=netloc).geturl(), {"Host": host + port}, {"sni_hostname": host}


def _checked(url: str) -> tuple:
    u = (url or "").strip().rstrip("/")
    sp = urlsplit(u)
    if sp.scheme not in ("http", "https") or not sp.hostname:
        raise CatalogueError("The base URL must start with http:// or https:// and name a host.")
    host = sp.hostname.lower().strip("[]")
    if host in ("localhost", "metadata.google.internal") or host.endswith(".localhost"):
        raise CatalogueError("The base URL may not point at the scanner itself.")
    try:
        addrs = _addresses(host)
    except (OSError, ValueError):
        raise CatalogueError(f"The host {host} could not be resolved.")
    own = None
    for ip in addrs:
        # the one address rule (connectors' url_guard: link-local, metadata incl. Azure/Oracle, NAT64/6to4
        # unwrapped); private bank networks stay allowed, and the scanner box itself / loopback never
        ip = url_guard._unwrap(ip)
        if own is None:
            own = _own_addresses()
        if url_guard.refusal(str(ip), allow_private=True) or ip.is_loopback or ip in own:
            raise CatalogueError(f"The base URL resolves to {ip}: loopback, link-local, multicast, cloud "
                                 "metadata or this server's own address may not be scanned.")
    if not addrs:
        raise CatalogueError(f"The host {host} could not be resolved.")
    return u, host, addrs


def refuse_hand_made_api(new_type, current_type=None) -> None:
    """An "api" asset comes only from the API catalogue (create_api: base-URL check, spec, classification),
    never from typing "api" on an ordinary asset (create / edit / bulk edit). Raises CatalogueError."""
    if str(new_type or "").strip().lower() == "api" and str(current_type or "").strip().lower() != "api":
        raise CatalogueError("An API is added from Assets > APIs (upload or probe its spec), so its base URL is "
                             "checked; the asset type cannot be set to \"api\" by hand.")


def find_host(db: Session, tid: int, host: str):
    h = (host or "").lower()
    if not h:
        return None
    return (db.query(ITAsset)
            .filter(ITAsset.tenant_id == tid, ITAsset.asset_type != "api",
                    or_(func.lower(ITAsset.host_name) == h, ITAsset.ip_address == h, func.lower(ITAsset.name) == h))
            .order_by(ITAsset.id).first())


def _counts(parsed: dict) -> tuple[int, int]:
    ops = parsed["operations"]
    if parsed["format"] == "graphql":
        reads = sum(1 for o in ops if o["method"] == "QUERY")
    else:
        reads = sum(1 for o in ops if o["method"].lower() in SAFE_METHODS)
    return reads, len(ops) - reads


def find_api_by_base_url(db: Session, tid: int, url: str):
    """The API asset (any source: spec upload, probe, gateway connector) with this normalised base URL."""
    key = normalise_base_url(url)
    if not key:
        return None
    for a in db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api").all():
        if normalise_base_url((a.platform_properties or {}).get("base_url") or "") == key:
            return a
    return None


def create_api(db: Session, tid: int, *, text: str, filename: str = "", base_url: str | None = None,
               name: str | None = None, internet_facing: bool = False, test_environment: bool = False,
               rate_limit_rps: int | None = None, host_asset_id: int | None = None,
               source_url: str | None = None, user=None, parsed: dict | None = None) -> ITAsset:
    """Parse the spec and add the API to the catalogue: its asset (new, or the gateway-read asset with the
    same normalised base URL), its spec row and the "runs_on" edge. Raises CatalogueError/SpecError.
    parsed: parse_spec(text, filename) when the caller already has it (the probe), so the spec is read once."""
    from .runner import clean_deep    # runner imports this module
    parsed, name = clean_deep(parsed or parse_spec(text, filename)), clean_deep(name)
    base = check_base_url(base_url or (parsed["base_urls"][0] if parsed["base_urls"] else ""))
    asset = find_api_by_base_url(db, tid, base)
    if asset is not None and db.query(ApiSpec.id).filter(ApiSpec.asset_id == asset.id).first():
        raise CatalogueError(f"An API with base URL {base} is already in the catalogue.")
    reads, writes = _counts(parsed)
    host = urlsplit(base).hostname or ""
    # same property names as the gateway connectors (base_url, version, auth_type, internet_facing)
    described = {"base_url": base, "version": parsed["version"] or None,
                 "auth_type": ",".join(sorted(parsed["auth_types"])) or None, "internet_facing": bool(internet_facing),
                 "title": parsed["title"]}
    catalogue = {"spec_format": parsed["format"], "test_environment": bool(test_environment),
                 "rate_limit_rps": tools.clamp_rps(rate_limit_rps), "operation_count": len(parsed["operations"]),
                 "read_operations": reads, "write_operations": writes, "source": "probe" if source_url else "upload",
                 "source_url": source_url, "filename": filename or None, "has_login": False}
    if asset is None:
        asset = ITAsset(tenant_id=tid, name=(name or parsed["title"] or host)[:255], asset_type="api",
                        platform_kind="api", platform_properties={**described, **catalogue}, host_name=host[:255],
                        internet_facing=bool(internet_facing), description=f"API ({parsed['format']}) at {base}",
                        status="active", origin_source="api-probe" if source_url else "api-catalogue",
                        last_seen_source="api-probe" if source_url else "api-catalogue", last_seen_at=datetime.utcnow())
        db.add(asset)
        db.flush()
    else:   # the gateway already knows this API: keep what it read, add what the spec says it lacks
        props = dict(asset.platform_properties or {})
        props.update({k: v for k, v in described.items() if props.get(k) in (None, "", [])})
        props.update(catalogue)
        asset.platform_properties = props
        asset.platform_kind = "api"
    doc = parsed["document"]
    db.add(ApiSpec(tenant_id=tid, asset_id=asset.id, spec_format=parsed["format"], filename=filename or None,
                   source_url=source_url, document=doc if isinstance(doc, str) else json.dumps(doc)))
    hostrow = None
    if host_asset_id:
        hostrow = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id == host_asset_id,
                                           ITAsset.asset_type != "api").first()
        if hostrow is None:
            raise CatalogueError("The host asset was not found.")
    ensure_edge(db, tid, asset, hostrow or find_host(db, tid, host), "runs_on", "API catalogue", user)
    db.commit()
    db.refresh(asset)
    return asset


def ensure_edge(db: Session, tid: int, src: ITAsset, dst, rel: str, notes: str, user) -> None:
    """src -rel-> dst once (an API runs_on its host, runs_in its repo); nothing when dst is None."""
    if dst is None or db.query(AssetRelationship.id).filter_by(
            source_asset_id=src.id, target_asset_id=dst.id, relationship_type=rel).first():
        return
    db.add(AssetRelationship(tenant_id=tid, source_asset_id=src.id, target_asset_id=dst.id, relationship_type=rel,
                             notes=notes, created_by_id=getattr(user, "id", None),
                             created_by_name=getattr(user, "email", None) or notes))


def get_api(db: Session, tid: int, asset_id: int):
    a = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id == asset_id, ITAsset.asset_type == "api").first()
    if a is None:
        return None, None
    return a, db.query(ApiSpec).filter(ApiSpec.asset_id == a.id).first()


def update_api(db: Session, tid: int, asset_id: int, *, test_environment=None, rate_limit_rps=None,
               internet_facing=None, auth_header=None, auth_scheme=None, auth_value=None,
               rate_burst=None, rate_limit_check=None) -> ITAsset:
    """Change the catalogue settings. auth_value: None keep, "" remove, else the new login (encrypted)."""
    a, spec = get_api(db, tid, asset_id)
    if a is None:
        raise CatalogueError("API not found.")
    props = dict(a.platform_properties or {})
    if test_environment is not None:
        props["test_environment"] = bool(test_environment)
    if rate_limit_rps is not None:
        props["rate_limit_rps"] = tools.clamp_rps(rate_limit_rps)
    if rate_burst is not None:      # the rate-limit check's burst size (API4); never a flood
        props["rate_burst"] = max(BURST_MIN, min(BURST_MAX, int(rate_burst)))
    if rate_limit_check is not None:    # a production API gets the burst only when the bank turns this on
        props["rate_limit_check"] = bool(rate_limit_check)
    if internet_facing is not None:
        props["internet_facing"] = a.internet_facing = bool(internet_facing)
    if spec is not None:
        if auth_header is not None:
            spec.auth_header = (auth_header or "Authorization").strip()[:80]
        if auth_scheme in ("bearer", "raw"):
            spec.auth_scheme = auth_scheme
        if auth_value is not None:
            spec.auth_secret_encrypted = encrypt_secret(auth_value) if auth_value else None
        props["has_login"] = bool(spec.auth_secret_encrypted)
        props["auth_header"] = spec.auth_header or "Authorization"
    a.platform_properties = props       # new dict: JSON column change is detected
    db.commit()
    db.refresh(a)
    return a


def _open_findings(db: Session, tid: int, ids: list) -> dict:
    if not ids:
        return {}
    rows = (db.query(VulnerabilityAssetLink.asset_id, Vulnerability.id)
            .join(Vulnerability, Vulnerability.id == VulnerabilityAssetLink.vulnerability_id)
            .filter(Vulnerability.tenant_id == tid, VulnerabilityAssetLink.asset_id.in_(ids),
                    still_open()).all())
    out: dict = {}
    for aid, vid in rows:
        out.setdefault(aid, []).append(vid)
    return out


def _runs_on(db: Session, ids: list) -> dict:
    if not ids:
        return {}
    rows = (db.query(AssetRelationship.source_asset_id, ITAsset.id, ITAsset.name)
            .join(ITAsset, ITAsset.id == AssetRelationship.target_asset_id)
            .filter(AssetRelationship.source_asset_id.in_(ids), AssetRelationship.relationship_type == "runs_on")
            .all())
    return {s: {"id": i, "name": n} for s, i, n in rows}


CATALOGUE_SOURCES = {"upload": "Spec upload", "probe": "Spec probe", "code": "Code"}   # `source` the catalogue itself sets


def found_by(p: dict) -> list:
    """Every source that found the API (one list for the API list, the bank map and the detail): found_by, written by
    the discovery sources and connectors, plus the catalogue's own source (upload / probe / code) a merge may lack."""
    labels = set(p.get("found_by") or [])
    if p.get("source") in CATALOGUE_SOURCES:
        labels.add(CATALOGUE_SOURCES[p["source"]])
    return sorted(labels) or ["Catalogue"]


def _row(a: ITAsset, findings: dict, hosts: dict) -> dict:
    p = a.platform_properties or {}
    return {"id": a.id, "name": a.name, **{k: p.get(k) for k in (
        "base_url", "spec_format", "version", "title", "auth_type", "test_environment", "rate_limit_rps", "rate_burst", "rate_limit_check", "gateway",
        "operation_count", "read_operations", "write_operations", "source", "source_url", "has_login",
        "auth_header", "last_scan_job_id", "last_scan_at", "last_scan_depth", "last_scan_note", "scan_queued_at",
        "scan_queued_depth", "scan_schedule_seconds", "scan_schedule_depth", "scan_next_run_at")},
        "internet_facing": bool(a.internet_facing), "runs_on": hosts.get(a.id), "found_by": found_by(p),
        "open_finding_ids": findings.get(a.id, [])}


def list_apis(db: Session, tid: int) -> list:
    apis = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api").order_by(ITAsset.name).all()
    ids = [a.id for a in apis]
    f, h = _open_findings(db, tid, ids), _runs_on(db, ids)
    return [_row(a, f, h) for a in apis]


def api_detail(db: Session, tid: int, asset_id: int) -> dict | None:
    a, spec = get_api(db, tid, asset_id)
    if a is None:
        return None
    out = _row(a, _open_findings(db, tid, [a.id]), _runs_on(db, [a.id]))
    ops = []
    if spec is not None:
        try:
            ops = parse_spec(spec.document, "x.graphql" if spec.spec_format == "graphql" else "")["operations"]
        except SpecError:
            ops = []
        out["auth_scheme"] = spec.auth_scheme or "bearer"
    out["operations"] = ops[:2000]
    from .test_users import list_test_users
    out["test_users"] = list_test_users(db, a.id)
    return out


# ── probe ─────────────────────────────────────────────────────────────────────────────────────

def _fetch(url: str, pin=None) -> str | None:
    """One GET, no redirects (a redirect could lead to another host), 10 MB cap, 6 s timeout; to the pinned
    address when given (pin_base_url)."""
    import httpx
    url, extra, ext = pinned(url, pin)
    try:
        # verify=False: bank-internal APIs often use an internal CA; we only read a public spec document
        with httpx.Client(timeout=6.0, follow_redirects=False, verify=False) as c:  # noqa: S501
            with c.stream("GET", url, headers={"Accept": "application/json, application/yaml", **extra},
                          extensions=ext) as r:
                if r.status_code != 200:
                    return None
                buf = b""
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_SPEC_BYTES:
                        return None
                return buf.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — unreachable / TLS / timeout = no spec there
        return None


PROBE_MAX_ASSETS = 20        # per call: the probe runs inside the request and prod is one backend process
PROBE_DEADLINE_S = 60


def probe_web_assets(db: Session, tid: int, asset_ids: list | None = None, fetch=_fetch, user=None,
                     deadline_s: float = PROBE_DEADLINE_S) -> dict:
    """GET the usual spec paths on up to PROBE_MAX_ASSETS web assets (or the given ones), within an overall
    deadline, and catalogue each spec found. not_checked = asset ids left for the next call."""
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type != "api")
    q = q.filter(ITAsset.id.in_(asset_ids)) if asset_ids else q.filter(func.lower(ITAsset.asset_type).in_(_WEB_TYPES))
    found, checked, not_checked = [], 0, []
    stop_at = time.monotonic() + deadline_s
    for host_asset in q.order_by(ITAsset.id).limit(200).all():
        if checked >= PROBE_MAX_ASSETS or time.monotonic() >= stop_at:
            not_checked.append(host_asset.id)
            continue
        host = (host_asset.host_name or host_asset.ip_address or "").strip().lower()
        if not host:
            continue
        try:
            _, pin = pin_base_url(f"https://{host}")    # never the scanner box / loopback / cloud metadata
        except CatalogueError:
            continue
        checked += 1
        for origin in (f"https://{host}", f"http://{host}"):
            hit = _probe_one(db, tid, host_asset, origin, fetch, user, stop_at, pin)
            if hit:
                found.append(hit)
                break
    return {"checked": checked, "found": found, "not_checked": not_checked}


def _probe_one(db, tid, host_asset, origin, fetch, user, stop_at=float("inf"), pin=None):
    for path in PROBE_PATHS:
        if time.monotonic() >= stop_at:
            return None
        url = origin + path
        ok, _ = tools.allowed("GET", url, origin, test_environment=False)
        if not ok:
            continue
        text = fetch(url, pin)
        if not text:
            continue
        try:
            parsed = parse_spec(text, path)
        except SpecError:
            continue
        if parsed["format"] == "graphql":
            continue
        # the spec's own server on this host, else the origin it was found on (never another host)
        base = next((u for u in parsed["base_urls"] if tools.host_of(u) == tools.host_of(origin)), origin)
        try:
            a = create_api(db, tid, text=text, filename=path.rsplit("/", 1)[-1], base_url=base,
                           host_asset_id=host_asset.id, source_url=url, user=user, parsed=parsed)
        except CatalogueError as e:          # already catalogued, or an unusable base URL
            db.rollback()
            return {"host_asset_id": host_asset.id, "spec_url": url, "skipped": str(e)}
        return {"host_asset_id": host_asset.id, "spec_url": url, "api_asset_id": a.id, "name": a.name}
    return None
