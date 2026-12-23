"""Connector data -> the asset it reports on (one shared writer for CMDB, EDR, cloud, ...).

Each connector owns one section on the asset:

    platform_properties["connector_<provider>"] = {
        "status": "discovered", "source": "connector", "provider", "label", "category",
        "connection_id", "record_id", "last_seen", "synced_at",
        "data": {<the provider's registered asset_fields>},
    }

The asset page renders it as a card with no extra UI work. Which connectors report an
asset ("reported by") is simply which of these sections it carries. Registry fields
with a `score` become Risk Posture factors (risk_posture/telemetry.py). Standard
columns are only filled when empty, so agent, scan and manual values are never
overwritten.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional, Tuple
from grc.services import same_finding

logger = logging.getLogger(__name__)

PREFIX = "connector_"


def section_key(provider: str) -> str:
    return f"{PREFIX}{provider}"


def _dig(raw: Any, path: str) -> Any:
    cur = raw
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _plain(v: Any) -> Any:
    """JSON-safe, small: datetimes -> ISO, dicts with a display value -> that value."""
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, dict):
        for k in ("display_value", "name", "value", "@COMMON_NAME", "COMMON_NAME"):
            if v.get(k) not in (None, ""):
                return _plain(v[k])
        return {k: _plain(x) for k, x in list(v.items())[:20]}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in list(v)[:50]]
    if isinstance(v, str):
        return v[:500]
    return v


def pick_fields(fields: Iterable[Any], raw: Dict[str, Any]) -> Dict[str, Any]:
    """The registered fields present in a vendor record (empty values left out)."""
    out: Dict[str, Any] = {}
    for f in fields or ():
        v = _dig(raw or {}, f.path)
        if v in (None, "", [], {}):
            continue
        out[f.key] = _plain(v)
    return out


def _utc_naive(value: Any) -> Optional[datetime]:
    """A vendor time as naive UTC (the last_seen_at column's form); None when missing or unreadable."""
    try:
        dt = value if isinstance(value, datetime) else (
            datetime.fromisoformat(str(value).replace("Z", "+00:00")[:32]) if value else None)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt and dt.tzinfo else dt


def _iso(dt: Any) -> Optional[str]:
    if isinstance(dt, datetime):
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    return str(dt) if dt else None


# Keys that name a person; dropped from the full vendor record (owner rule: no personal data on assets).
_PERSONAL = ("email", "mail", "upn", "userprincipalname", "username", "user_name", "loggedonuser", "logged_on",
             "lastloggedon", "last_logged", "phone", "firstname", "first_name", "lastname", "last_name",
             "fullname", "full_name", "userdisplayname", "personid", "sipurl", "imei", "meid", "iccid", "udid",
             "accountname", "owner", "requester", "caller", "technician", "agent_name", "contact", "reporter", "researcher", "assignee", "password", "secret", "token", "apikey", "api_key",
             # EDR device records: last-login user, AD user DN, the associated person, the users list,
             # and sensor uninstall / activation codes (secrets)
             "login_user", "login_uid", "loggeduser", "userdistinguishedname", "associatedperson", "users",
             "middle_name", "uninstall_code", "uninstallcode", "activation_code", "activationcode",
             # CMDB person references: ServiceNow / Snipe-IT assigned_to, GLPI users_id(_tech), CA creation_user,
             # BMC Submitter / LastModifiedBy (snake-case *_by keys are caught by _personal itself)
             "assigned_to", "assignedto", "users_id", "creation_user", "submitter", "modifiedby", "createdby", "updatedby")
_MAX_ALL_FIELDS = 2000   # shortcut: hard cap per vendor record; raise if a vendor sends more


# Keys a substring above would catch that name no person: Slack's team.email_domain (the workspace's allowed
# sign-up domain) and Rocket.Chat's totalUserEmail2fa (a count of users).
_NOT_PERSONAL = ("email_domain", "totaluseremail2fa")


def _personal(key: str) -> bool:
    k = key.lower().replace("-", "").replace(" ", "")
    if k in _NOT_PERSONAL:
        return False
    # owned_by / managed_by / sys_created_by / last_mod_by ... name a person; managed_by_group does not end so.
    return k.endswith("_by") or any(p in k for p in _PERSONAL)


def flatten_record(raw: Any, prefix: str = "", out: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Every value the vendor sent, as {dotted.path: value}: nested objects are walked, lists of
    scalars kept whole, lists of objects indexed. Personal and secret keys are dropped."""
    out = {} if out is None else out
    if isinstance(raw, dict):
        for k, v in raw.items():
            if len(out) >= _MAX_ALL_FIELDS:
                break
            if _personal(str(k)):
                continue
            flatten_record(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(raw, (list, tuple)) and any(isinstance(x, (dict, list)) for x in raw):
        for i, x in enumerate(list(raw)[:200]):
            flatten_record(x, f"{prefix}.{i}", out)
    elif prefix and raw not in (None, "", [], {}):
        out[prefix] = _plain(raw)
    return out


def write_section(asset, *, provider: str, label: str, category: str, connection_id: Optional[int],
                  record_id: Optional[str], data: Dict[str, Any], last_seen: Any = None,
                  extra: Optional[Dict[str, Any]] = None, raw: Optional[Dict[str, Any]] = None,
                  partial: bool = False) -> None:
    """Replace this provider's section on the asset (a new dict, so the JSON column is marked dirty).
    `raw` is the vendor's whole record: kept flattened in `all_fields` so nothing it sends is lost.
    `partial`: this sync read only part of the record, so every earlier field it lacks is kept."""
    props = dict(getattr(asset, "platform_properties", None) or {})
    old = props.get(section_key(provider)) if partial else None
    old = old if isinstance(old, dict) else {}
    fields = {**(old.get("all_fields") or {}), **(flatten_record(raw) if isinstance(raw, dict) and raw else {})}
    props[section_key(provider)] = {
        "status": "discovered", "source": "connector", "provider": provider, "label": label,
        "category": category, "connection_id": connection_id, "record_id": record_id,
        "last_seen": _iso(last_seen), "synced_at": datetime.now(timezone.utc).isoformat(),
        "data": {**(old.get("data") or {}), **(data or {})}, **(extra or {}),
        **({"all_fields": dict(list(fields.items())[-_MAX_ALL_FIELDS:])} if fields else {}),
    }
    asset.platform_properties = props


_GLUED = re.compile(r"(?<=[a-z])(?=[A-Z0-9])")


def same_shape(columns: Dict[str, Any]) -> Dict[str, Any]:
    """Connector column values in the form the agent / agentless paths store them (owner rule: the same
    result whichever path read the host): MAC as aa:bb:cc:dd:ee:ff, 'Windows11' as 'Windows 11'."""
    from grc.modules.asset_discovery.services.dhcp_enrich import normalize_mac
    out = dict(columns)
    if isinstance(out.get("primary_mac"), str):
        out["primary_mac"] = normalize_mac(out["primary_mac"]) or out["primary_mac"]
    os_v = out.get("os_version")
    if isinstance(os_v, str) and os_v.lower().startswith("windows"):
        out["os_version"] = _GLUED.sub(" ", os_v)          # Defender: 'Windows11', 'WindowsServer2022'
    return out


def _fill_os(asset, data: Dict[str, Any]) -> None:
    """OS family / normalized key / build / edition from the connector's OS text, through the same parser the
    agentless collect uses, so CIS matching and the OS screens read a connector host like a scanned one.
    An OS an agent or scan already detected is never touched."""
    if getattr(asset, "os_family", None):
        return
    text = " ".join(str(v) for v in (getattr(asset, "os_version", None), data.get("os_release")) if v)
    try:
        from grc.modules.compliance_plugins.services.os_detector import normalize_os_string
        fam, norm, build, edition = normalize_os_string(text)
    except Exception:  # noqa: BLE001 - OS parsing must never break the sync
        logger.warning("connector OS normalise failed for %r", text, exc_info=True)
        return
    fill_empty(asset, {"os_family": fam, "os_normalized": norm, "os_build": build, "os_edition": edition})


def fill_empty(asset, columns: Dict[str, Any]) -> None:
    """Set a column only when the asset has no value yet and the connector gives one."""
    for col, val in columns.items():
        if val in (None, "") or not hasattr(asset, col):
            continue
        if getattr(asset, col, None) in (None, ""):
            setattr(asset, col, val)


def reported_by(asset) -> List[Dict[str, Any]]:
    """[{provider, label, category, last_seen}] for every connector that reports this asset."""
    pp = getattr(asset, "platform_properties", None)
    if not isinstance(pp, dict):
        return []
    return [{"provider": s.get("provider") or k[len(PREFIX):], "label": s.get("label"), "category": s.get("category"),
             "last_seen": s.get("last_seen") or s.get("synced_at")}
            for k, s in pp.items() if k.startswith(PREFIX) and isinstance(s, dict)]


EDR_FRESH_DAYS = 7  # Risk Posture's EDR freshness window (risk_posture/telemetry.py)


def edr_protection(asset, now: Optional[datetime] = None) -> List[str]:
    """Labels of EDR connectors that protect this asset: sensor installed (Defender also lists devices it
    only discovered, onboarding "CanBeOnboarded") and reported within EDR_FRESH_DAYS.
    The asset page's Security snapshot applies the same rule (assets/[id]/_overview-map.ts)."""
    now = now or datetime.now(timezone.utc)
    pp = getattr(asset, "platform_properties", None)
    out = []
    for k, s in (pp.items() if isinstance(pp, dict) else ()):
        if not (k.startswith(PREFIX) and isinstance(s, dict) and s.get("category") == "edr"):
            continue
        if str((s.get("data") or {}).get("onboarding", "onboarded")).lower() != "onboarded":
            continue
        try:
            seen = datetime.fromisoformat(str(s.get("last_seen") or s.get("synced_at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        if (now - seen).total_seconds() <= EDR_FRESH_DAYS * 86400:
            out.append(s.get("label") or s.get("provider") or k[len(PREFIX):])
    return out


def _journal_created(db, asset, label: str) -> None:
    """New rows are not dirty, so the change journal never sees them: record the creation here."""
    try:
        from grc.models import AuditLog
        from grc.services.asset_change_log import ACTION
        db.add(AuditLog(tenant_id=asset.tenant_id, user_id=None, action=ACTION, resource_type="it_asset",
                        resource_id=asset.id,
                        changes={"detail": f"Asset created from {label}", "source": "connector", "fields": [],
                                 "sections": {}, "total_fields": 0, "truncated": 0}))
    except Exception:  # noqa: BLE001 - journalling must never break the sync
        logger.warning("connector asset creation journal failed", exc_info=True)


def upsert_reported_asset(db, *, tenant_id: int, meta, connection_id: Optional[int], record_id: Optional[str],
                          identity: Dict[str, Any], columns: Dict[str, Any], raw: Dict[str, Any],
                          last_seen: Any = None, extra: Optional[Dict[str, Any]] = None,
                          create: bool = True, partial: bool = False) -> Tuple[Optional[Any], bool]:
    """Match (serial, MAC, FQDN, host name, IP, name) or create the asset a connector record is
    about, write the provider's section and fill empty columns. Returns (asset, created)."""
    from grc.models import ITAsset
    from grc.modules.connectors.sync_runner import _match_ci_asset
    host = identity.get("host_name") or None
    ident = SimpleNamespace(serial_number=identity.get("serial_number") or None,
                            mac_address=identity.get("mac_address") or None,
                            fqdn=identity.get("fqdn") or (host if host and "." in host else None),
                            host_name=host, ip_address=identity.get("ip_address") or None,
                            name=identity.get("name") or host)
    if not any((ident.serial_number, ident.mac_address, ident.fqdn, host, ident.ip_address, ident.name)):
        return None, False
    asset = _match_ci_asset(db, tenant_id, ident)
    created = asset is None
    if created:
        if not create:
            return None, False
        asset = ITAsset(tenant_id=tenant_id, name=ident.name or ident.ip_address or record_id or meta.label,
                        asset_type="infrastructure", origin_source="connector")
        db.add(asset)
    registered = {f.column: _dig(raw, f.path) for f in meta.asset_fields if f.column}
    shaped = same_shape({**{k: v for k, v in registered.items() if isinstance(v, (str, int, float))}, **columns})
    for col in ("primary_mac", "os_version"):   # this connector's own earlier value, stored before it was shaped
        cur = getattr(asset, col, None)
        if cur and cur != shaped.get(col) and same_shape({col: cur})[col] == shaped.get(col):
            setattr(asset, col, shaped[col])
    fill_empty(asset, shaped)
    data = pick_fields(meta.asset_fields, raw)
    _fill_os(asset, data)
    write_section(asset, provider=meta.provider, label=meta.label, category=meta.category,
                  connection_id=connection_id, record_id=record_id,
                  data=data, last_seen=last_seen, extra=extra, raw=raw, partial=partial)
    # Last seen = when the vendor last heard from the device (an off PC must not look seen at every sync);
    # a fresher agent / scan time is kept, but this connector corrects its own earlier value. No vendor time: sync time.
    source = f"{meta.category}:{meta.provider}"
    seen = min(_utc_naive(last_seen) or datetime.utcnow(), datetime.utcnow())
    if asset.last_seen_at is None or seen > asset.last_seen_at or asset.last_seen_source == source:
        asset.last_seen_at = seen
        asset.last_seen_source = source
    db.flush()
    if created:
        _journal_created(db, asset, meta.label)
    return asset, created


# ─── Risk Posture: a registered field's value -> risk 0..1 ───────────────────────

def _score_date(value: Any) -> Optional[datetime]:
    """A vendor date as naive UTC: ISO text, or Unix epoch seconds / milliseconds (CA SDM, Duo, ...)."""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        n = float(value)
        try:
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00")[:32])
    except ValueError:
        return None
    return d.replace(tzinfo=None) if d.tzinfo is None else d.astimezone(timezone.utc).replace(tzinfo=None)


def score_value(fdef, value: Any, now: Optional[datetime] = None) -> Optional[float]:
    """Risk 0..1 for a field value under its registry `score`, or None when the value is not scored.
    date: {"past": r} = r once the date has passed, {"past": r, "days": n} = r once it is n days old,
    {"older_than_days": n} = full risk once it is more than n days old.
    list: the riskiest named item (a list naming none of the scored values is not scored)."""
    rule = fdef.score or {}
    if value is None or not rule:
        return None
    if fdef.type == "date":
        if "past" not in rule and "older_than_days" not in rule:
            return None
        d = _score_date(value)
        if d is None:
            return None
        now = now or datetime.utcnow()
        if "older_than_days" in rule:  # a last-seen / last-contact date: full risk once it is that stale
            return 1.0 if d < now - timedelta(days=int(rule["older_than_days"])) else 0.0
        cutoff = now - timedelta(days=float(rule.get("days") or 0))  # {"past": r, "days": n}: r once n days past
        return float(rule["past"]) if d < cutoff else 0.0
    if isinstance(value, (list, tuple)):
        hits = [float(rule[k]) for k in (str(x).strip().lower() for x in value) if k in rule]
        return max(hits) if hits else None
    if fdef.type == "number":
        try:
            # str(...).rstrip("%"): some vendors send a percentage string ("81%", GravityZone riskScore.value)
            v, lo, hi = float(str(value).strip().rstrip("%")), float(rule["lo"]), float(rule["hi"])
        except (KeyError, TypeError, ValueError):
            return None
        if hi == lo:
            return None
        return max(0.0, min(1.0, (v - lo) / (hi - lo)))
    key = str(value).strip().lower()
    return float(rule[key]) if key in rule else None


# ─── Inventory: "reported by" + connector-field facets and filters ───────────────

def _connected_providers(db, tenant_ids) -> List[Any]:
    from grc.models import IntegrationConnection
    from grc.modules.connectors.registry import get_provider_meta
    keys = {k for (k,) in db.query(IntegrationConnection.integration_type)
            .filter(IntegrationConnection.tenant_id.in_(list(tenant_ids))).distinct()}
    return [m for m in (get_provider_meta(k) for k in sorted(keys)) if m]


def section_present(provider: str):
    """SQL predicate: the asset carries this connector's section."""
    from grc.models import ITAsset
    # as text: a JSON-typed IS NOT NULL is true for a missing key on some backends (JSON_QUOTE(NULL) = 'null')
    return ITAsset.platform_properties[section_key(provider)].as_string().isnot(None)


def field_equals(provider: str, key: str, value: str):
    """SQL predicate: connector field == value (compared as text)."""
    from grc.models import ITAsset
    return ITAsset.platform_properties[(section_key(provider), "data", key)].as_string() == value


def facet_counts(db, tenant_ids) -> Dict[str, Any]:
    """{"reported_by": {provider: {label, count}},
        "connector_fields": {"<provider>.<key>": {label, provider, values: {value: count}}}}
    for the connectors this tenant has connected (one grouped query per facet)."""
    from sqlalchemy import func
    from grc.models import ITAsset
    base = lambda *q: db.query(*q).filter(ITAsset.tenant_id.in_(list(tenant_ids)))  # noqa: E731
    reported: Dict[str, Any] = {}
    fields: Dict[str, Any] = {}
    for meta in _connected_providers(db, tenant_ids):
        n = base(func.count(ITAsset.id)).filter(section_present(meta.provider)).scalar() or 0
        if not n:
            continue
        reported[meta.provider] = {"label": meta.label, "category": meta.category, "count": int(n)}
        for f in meta.asset_fields:
            if not f.facet:
                continue
            col = ITAsset.platform_properties[(section_key(meta.provider), "data", f.key)].as_string()
            rows = base(col, func.count(ITAsset.id)).filter(section_present(meta.provider)).group_by(col).all()
            values = {str(v): int(c) for v, c in rows if v not in (None, "")}
            if values:
                fields[f"{meta.provider}.{f.key}"] = {"label": f"{meta.label}: {f.label}", "provider": meta.provider,
                                                      "values": values}
    return {"reported_by": reported, "connector_fields": fields}


# ─── Extra device reads (software / open CVEs / agent-shape blocks), the same places the agent writes ──────

def land_host_reads(asset, reads: Optional[Dict[str, Dict[str, Any]]], provider: Optional[str] = None) -> None:
    """Agent-shape blocks a connector read (Defender antivirus health -> platform_properties.defender), so Risk
    Posture and the asset screens read them like the agent's. A block the host agent / agentless read succeeded
    for is never touched; a connector-written one is refreshed. With `provider`, the block records its writer and
    a None (no longer reported) drops only a block that same provider wrote."""
    if not reads:
        return
    from grc.modules.asset_discovery.services.platform_collectors.status import discovered
    props = dict(getattr(asset, "platform_properties", None) or {})
    for key, data in reads.items():
        cur = props.get(key)
        if isinstance(cur, dict) and cur.get("status") == "discovered" and cur.get("source") != "connector":
            continue
        if data is None:  # the connector no longer reports it: drop only a block a connector (this one) wrote
            if isinstance(cur, dict) and cur.get("source") == "connector" and (provider is None or cur.get("provider") == provider):
                props.pop(key)
            continue
        if key == "security_products" and isinstance(cur, dict) and isinstance(cur.get("data"), dict):
            data = _merge_products(cur["data"], data)  # two EDR connectors on one host each keep their entry
        props[key] = {**discovered(data), "source": "connector", **({"provider": provider} if provider else {})}
    asset.platform_properties = props


def _merge_products(cur: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """security_products lists (antivirus by name, edr_xdr by product): the new connector's entries replace
    its own earlier ones, another connector's entries stay."""
    out = dict(cur)
    for lst, key in (("antivirus", "name"), ("edr_xdr", "product")):
        if lst in new:
            mine = {e.get(key) for e in new[lst] if isinstance(e, dict)}
            out[lst] = [e for e in cur.get(lst) or [] if isinstance(e, dict) and e.get(key) not in mine] + list(new[lst])
    return out


def land_software(db, asset, items: Optional[List[Dict[str, Any]]], scope: Optional[Iterable[str]] = None,
                  source: Optional[str] = None) -> bool:
    """A connector's installed-program list -> asset.detected_software_json through the agent's own enrich step.
    Only when the asset has no list yet or the last one came from this same source: the agent's read wins.
    `scope`: this sync read only the programs so named (a per-application read going round over syncs), so the
    list's other programs stay; `source` names the connector's program source when `items` is empty."""
    if items is None:
        return False
    sources = {str(i.get("source")) for i in items if isinstance(i, dict)} or {source or "connector"}
    current = [e for e in (getattr(asset, "detected_software_json", None) or []) if isinstance(e, dict)]
    if any(str(e.get("source")) not in sources for e in current):
        return False
    if scope is not None:
        read = {" ".join(str(n).lower().split()) for n in scope}
        items = [e for e in current if " ".join(str(e.get("name") or "").lower().split()) not in read] + list(items)
        if not items and not current:
            return False
    from grc.modules.compliance_plugins.services.software_normaliser import enrich_inventory, preserve_promotions
    asset.detected_software_json = preserve_promotions(current, enrich_inventory(db, items))
    try:
        from grc.modules.compliance_plugins.services.security_classifier import apply_posture
        apply_posture(asset)
    except Exception:  # noqa: BLE001 - posture is derived; never lose the inventory over it
        logger.exception("connector software: security posture computation failed")
    return True


def write_connector_vulns(db, *, tenant_id: int, provider: str, label: str, batches, complete: bool) -> int:
    """Open CVEs a connector reports per device -> the vulnerability register, through the same writer and in the
    same row shape the agent's package-CVE match uses (_rrow + _write_rows), source 'connector:<provider>'.
    `batches` = [(asset, host, [cve dicts])]. A CVE the connector stops reporting is closed as fixed, unless the
    read was cut short. A host whose CVE set did not change since the last sync is skipped (no rewrite).
    An analyst's decision on a finding (accepted, false positive, in progress...) is never reset, a CVE another
    source already holds open on the host is not added twice (the connector joins that finding's sources,
    services/same_finding.py), and one sync writes at most CVE_ROWS_PER_SYNC rows
    (each new finding is classified, possibly by the AI model): the hosts left over follow on the next sync."""
    import hashlib
    from grc.models import Vulnerability
    from grc.modules.pentest.dedup_tables import severity_from_cvss
    from grc.modules.pentest.repo_scan_tools import _rrow
    from grc.modules.pentest.service import _close_fixed_agent_findings, _dedup_findings, _write_rows
    src = f"connector:{provider}"[:50]
    merged: Dict[int, list] = {}  # one asset named by several records (names on one IP, a stale + a live agent):
    for asset, host, cves in batches:  # one batch, else each batch's closure pass would close the others' CVEs
        if asset.id in merged:
            merged[asset.id][2].extend(cves or [])
        else:
            merged[asset.id] = [asset, host, list(cves or [])]
    if complete and len(merged) > 1 and not any(m[2] for m in merged.values()):
        complete = False  # an empty report for a whole fleet is "not measured", never "everything fixed"
    total = written = 0
    for asset, host, cves in merged.values():
        if written >= CVE_ROWS_PER_SYNC:
            break
        rows = []
        for c in cves:
            cve = str(c.get("cve") or "").strip()
            if not cve:
                continue
            sw = " ".join(x for x in (c.get("vendor"), c.get("software")) if x).replace("_", " ")
            comp = f"{c.get('software')}@{c.get('version')}" if c.get("software") else cve
            auth = severity_from_cvss(c.get("cvss")) if c.get("cvss") is not None else None
            fix = f"; fix: {c['fix']}" if c.get("fix") else ""
            # optional: a finding's own title / evidence / register columns (pentest findings, EASM CVEs)
            r = _rrow(asset.id, host or "", provider,
                      c.get("title") or f"{cve} in {sw} {c.get('version') or ''}".strip(),
                      auth or c.get("severity") or "info", component=comp[:120],
                      cve=cve if cve.upper().startswith("CVE-") else None, key=f"{cve}:{comp}",
                      evidence=c.get("evidence") or f"{label} reports {cve} on {sw} {c.get('version') or ''} "
                               f"(exploitability: {c.get('exploitability') or 'unknown'}{fix})",
                      cvss=c.get("cvss"), severity_authoritative=bool(auth))
            r["fields"].update({k: v for k, v in (c.get("fields") or {}).items()
                                if v not in (None, "", []) and k not in ("source", "status", "severity")})
            r["fields"].update(source=src, plugin_family=c.get("family") or f"{label} (vulnerability management)")
            rows.append(r)
        digest = hashlib.sha1("|".join(sorted(f"{r['vid']}:{r['fields']['severity']}" for r in rows))
                              .encode()).hexdigest()
        props = dict(getattr(asset, "platform_properties", None) or {})
        marks = dict(props.get("connector_vulns") or {})
        if (marks.get(provider) or {}).get("digest") == digest:
            continue
        status, held = _register_state(db, tenant_id, asset.id, [r["vid"] for r in rows], src)
        start = datetime.utcnow()
        for r in rows:  # another source's open finding of this CVE: the connector is listed on it, no new row
            target = held.get(same_finding.norm_cve(r["cve_id"])) if r["vid"] not in status else None
            if target is not None:
                same_finding.attach(target, same_finding.source_key(src), seen_at=start, vuln_id=r["vid"],
                                    severity=r["fields"].get("severity"), cvss=r["fields"].get("cvss_score"))
        rows = [r for r in rows if r["vid"] in status or same_finding.norm_cve(r["cve_id"]) not in held]
        for r in rows:
            if r["vid"] in status:                   # an existing finding: the analyst's state stays
                r["fields"].pop("status", None)
                if status[r["vid"]] != "open":
                    for k in ("severity", "severity_authoritative"):
                        r["fields"].pop(k, None)
        written += len(rows)
        if rows:
            total += _write_rows(db, tenant_id, asset.id, _dedup_findings(rows))
            if complete:
                _close_fixed_agent_findings(db, tenant_id, asset.id, start, _src_filter=(Vulnerability.source == src),
                                            _closed_by="CONNECTOR_VERIFIED", _basis=f"{provider}_no_longer_reports")
        elif complete:
            _close_all_from(db, tenant_id, asset.id, src, provider, start)  # the connector now reports none open
        marks[provider] = {"digest": digest, "open": len(rows), "synced_at": datetime.now(timezone.utc).isoformat()}
        props["connector_vulns"] = marks
        asset.platform_properties = props
        db.commit()
    return total


CVE_ROWS_PER_SYNC = 5_000


def _register_state(db, tenant_id: int, asset_id: int, vids: List[str], src: str):
    """({vuln_id: status} of these findings already in the register, {CVE: another source's open finding of
    it on this asset (the oldest)})."""
    from grc.models import Vulnerability as V, VulnerabilityAssetLink as L
    from grc.modules.pentest.service import _CLOSED_STATUSES
    status = dict(db.query(V.vuln_id, V.status).filter(V.tenant_id == tenant_id, V.vuln_id.in_(vids)).all()) if vids else {}
    held: Dict[str, object] = {}
    for v in (db.query(V).join(L, L.vulnerability_id == V.id)
              .filter(L.asset_id == asset_id, V.tenant_id == tenant_id, V.source != src, V.cve_id.isnot(None),
                      V.status.notin_(tuple(_CLOSED_STATUSES))).order_by(V.id).all()):
        held.setdefault(same_finding.norm_cve(v.cve_id), v)
    held.pop(None, None)
    return {k: (v or "open") for k, v in status.items()}, held


def _close_all_from(db, tenant_id: int, asset_id: int, src: str, provider: str,
                    since: Optional[datetime] = None) -> None:
    """Close every open finding `src` holds on this asset, as fixed (the connector reports none any more).
    Same closure fields as the pentest module's re-scan closure; decided states (accepted / false positive) stay.
    Findings `src` only joined (another source's, services/same_finding.py) and did not re-see from `since`
    drop it, and close when nobody else still sees them."""
    same_finding.release_unseen(db, tenant_id, asset_id, same_finding.source_key(src), since or datetime.utcnow(),
                                closed_by="CONNECTOR_VERIFIED", basis=f"{provider}_no_longer_reports")
    from grc.models import Vulnerability as V, VulnerabilityAssetLink as L
    from grc.modules.pentest.service import _CLOSED_STATUSES
    now = datetime.utcnow()
    for v in (db.query(V).join(L, L.vulnerability_id == V.id)
              .filter(L.asset_id == asset_id, V.tenant_id == tenant_id, V.source == src,
                      V.status.notin_(tuple(_CLOSED_STATUSES))).all()):
        v.status, v.scanner_status, v.closed_at, v.resolved_at = "auto_closed_fixed", "not-detected", now, now
        v.closed_by = "CONNECTOR_VERIFIED"
        v.closure_evidence = {"basis": f"{provider}_no_longer_reports", "asset_id": asset_id,
                              "closed_at": now.isoformat() + "Z"}
