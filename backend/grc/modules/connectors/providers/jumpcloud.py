"""JumpCloud adapter — identity telemetry inbound.

Pulls JumpCloud Directory Insights events (portal / SSO / LDAP / RADIUS / device
logins and admin changes) and maps them to SecurityEvents. Modeled as a
SiemAdapter, like okta.py.

Auth: `x-api-key: <admin API key>`; MSP (multi-tenant) admins also send
`x-org-id`. Insights API: POST https://api.jumpcloud.com/insights/directory/v1/events
with {"service": ["all"], "start_time": "<iso>", "limit": n, "sort": "DESC"}; the next page
is requested with the `X-Search_after` response header as `search_after`.
Docs: https://docs.jumpcloud.com/api/insights/directory/1.0/index.html
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import guarded_http as requests

from ..base import SYNC_LIMITS, ConnectionTestResult, EndpointDevice, SecurityEvent, SiemAdapter, agent_status_from_last_seen
from ..registry import ProviderField, ProviderMeta
from . import _device_reports as rep
from ._adapter_kit import FETCH_TIMEOUT, iso_z, ok, parse_ts, probe

logger = logging.getLogger(__name__)

VENDOR = "JumpCloud"
INSIGHTS_URL = "https://api.jumpcloud.com/insights/directory/v1/events"
CONSOLE_API = "https://console.jumpcloud.com/api"
_PAGE = 1000


class JumpCloudAdapter(SiemAdapter):
    provider = "jumpcloud"

    def _headers(self) -> Dict[str, str]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError("JumpCloud API key missing")
        h = {"x-api-key": key, "Accept": "application/json"}
        if self.config.get("org_id"):
            h["x-org-id"] = str(self.config["org_id"]).strip()
        return h

    def _events(self, since: datetime, limit: int) -> List[Dict[str, Any]]:
        limit = max(1, limit)
        query: Dict[str, Any] = {"service": ["all"], "start_time": iso_z(since), "sort": "DESC"}
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            page = min(_PAGE, limit - len(rows))
            resp = requests.post(INSIGHTS_URL, headers=self._headers(), verify=self.verify_ssl,
                                 timeout=FETCH_TIMEOUT, json={**query, "limit": page})
            body = ok(VENDOR, resp, "Directory Insights read").json()
            batch = [r for r in body if isinstance(r, dict)] if isinstance(body, list) else []
            rows.extend(batch)
            # The next page's cursor comes back in the X-Search_after header (a JSON array).
            cursor = resp.headers.get("X-Search_after")
            if not cursor or len(batch) < page or len(rows) >= limit:
                break
            try:
                query = {**query, "search_after": json.loads(cursor)}
            except ValueError:
                break
        return rows

    def test_connection(self) -> ConnectionTestResult:
        return probe(VENDOR, lambda: self._events(datetime.now(timezone.utc) - timedelta(hours=1), 1))

    def fetch_events(self, *, since: Optional[datetime] = None, limit: int = 500) -> List[SecurityEvent]:
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        return [_to_event(r) for r in self._events(since, limit)[:limit]]

    # ─── device list: JumpCloud systems ───────────────────────────────
    devices_optional = True

    def fetch_devices(self, *, limit: int = 5000) -> List[EndpointDevice]:
        """Every system (v1 /systems, all pages), then the fleet-wide System Insights tables, joined on system_id:
        hardware / OS / uptime / Secure Boot / TPM / firewall / security center / BitLocker / disk encryption /
        patches / network interfaces, and the installed programs (macOS apps, Windows programs, Linux packages).
        A table the key may not read (or that is empty, e.g. System Insights off) is noted and changes nothing.
        One sync holds the System Insights rows of at most _INSIGHTS_WINDOW systems (memory): the rest follow on the
        next syncs (cursor "System Insights systems") and keep what their assets hold meanwhile."""
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            resp = requests.get(f"{CONSOLE_API}/systems", headers=self._headers(), verify=self.verify_ssl,
                                timeout=FETCH_TIMEOUT, params={"limit": _SYS_PAGE, "skip": len(rows)})
            body = ok(VENDOR, resp, "systems read").json() or {}
            batch = [r for r in body.get("results") or [] if isinstance(r, dict)]
            rows.extend(batch)
            if len(batch) < _SYS_PAGE:
                break
        rows = rows[:limit]
        self.read_notes: Dict[str, str] = {}
        self.unmatched: Dict[str, int] = {}
        ids = {_sid(r) for r in rows}
        rot = rep.rotation(self, "System Insights systems", rows, key=_sid, max_items=_INSIGHTS_WINDOW,
                           seconds=float("inf"))
        window = {_sid(r) for r in rot}
        rep.finish(self, rot)
        tables = {t: self._insights(t, ids, window) for t in _INSIGHTS}
        for t in _INSIGHTS:  # a cut-off table would give the last systems a short / wrong read: not used at all
            if self.read_notes.get(t) == "truncated" and t not in _SOFTWARE_TABLES:
                tables[t] = None
        software = {t: tables.pop(t) for t in _SOFTWARE_TABLES}
        sw_ok = any(v is not None for v in software.values()) and not any(
            self.read_notes.get(t) == "truncated" for t in _SOFTWARE_TABLES)  # a cut-off table shortens a list
        devices = []
        for r in rows:
            mine = _sid(r) in window
            d = _system_to_device(r, tables if mine else None, software if sw_ok and mine else None)
            d.partial = not mine
            devices.append(d)
        return devices

    def _insights(self, table: str, ids: set, window: set) -> Optional[Dict[str, List[Dict[str, Any]]]]:
        """system_id -> rows of one System Insights table (GET /api/v2/systeminsights/<table>, 10,000 a page) for
        the systems in this sync's window (the other rows are dropped page by page); None when it could not be
        read or came back empty."""
        limit = SYNC_LIMITS["software"]
        rows: List[Dict[str, Any]] = []
        seen: set = set()
        skip = 0
        try:
            while len(rows) < limit:
                resp = requests.get(f"{CONSOLE_API}/v2/systeminsights/{table}", headers=self._headers(),
                                    verify=self.verify_ssl, timeout=FETCH_TIMEOUT,
                                    params={"limit": _INSIGHTS_PAGE, "skip": skip})
                page = ok(VENDOR, resp, f"System Insights {table}").json()
                page = [r for r in page if isinstance(r, dict)] if isinstance(page, list) else []
                skip += len(page)
                seen.update(str(r.get("system_id")) for r in page)
                rows.extend(r for r in page if str(r.get("system_id")) in window)
                if len(page) < _INSIGHTS_PAGE:
                    break
        except Exception as exc:  # noqa: BLE001 - an optional table never fails the device sync
            logger.warning("JumpCloud System Insights %s not read: %s", table, exc)
            self.read_notes[table] = f"not read: {str(exc)[:200]}"
            return None
        if not seen:
            self.read_notes[table] = "empty: kept what the assets hold"
            return None
        self.read_notes[table] = "truncated" if len(rows) >= limit else f"{len(rows)} rows"
        out: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(str(r.get("system_id")), []).append(r)
        missing = len(seen - ids)
        if missing:  # rows for systems the systems list did not return (deleted since, or past the device limit)
            self.unmatched[f"System Insights {table}"] = missing
        return out


_SYS_PAGE = 100  # the v1 /systems page ceiling
_INSIGHTS_PAGE = 10_000  # the System Insights page ceiling
# Systems whose System Insights rows (~45 tables each) one sync holds; the rest follow on the next syncs.
# shortcut: every sync still pages each whole table to pick the window's rows (the tables take no system_id list).
_INSIGHTS_WINDOW = 2_000
# One row per system: kept whole under raw["insights"][table]. Lists (several rows per system) are kept whole too.
_ONE_ROW = ("system_info", "os_version", "uptime", "secureboot", "tpm_info", "windows_security_center", "alf",
            "chassis_info", "battery", "connectivity", "kernel_info", "azure_instance_metadata", "sharing_preferences",
            "wifi_status")
_MANY_ROWS = ("bitlocker_info", "disk_encryption", "patches", "windows_security_products", "interface_details",
              "sip_config")  # sip_config: one row per SIP flag
# Every other documented table that describes the machine, kept whole (scrubbed) under raw["insights"][table].
# Not read, as they are about people: users, logged_in_users, shadow, authorized_keys, user_ssh_keys, userassist,
# user_groups, groups (per-user groups on macOS / Linux), wifi_networks (the places a laptop has joined).
# windows_crashes is listed by the spec without a documented GET.
_LIST_TABLES = ("services", "scheduled_tasks", "startup_items", "launchd", "usb_devices", "mounts", "disk_info",
                "logical_drives", "certificates", "crashes", "chrome_extensions", "firefox_addons", "safari_extensions",
                "ie_extensions", "browser_plugins", "python_packages", "appcompat_shims", "alf_exceptions",
                "alf_explicit_auths", "azure_instance_tags", "cups_destinations", "dns_resolvers", "etc_hosts",
                "interface_addresses", "managed_policies", "shared_folders", "shared_resources",
                "system_controls")  # system_controls last: thousands of sysctl rows a Mac
_EXTENSION_TABLES = ("chrome_extensions", "firefox_addons", "safari_extensions", "ie_extensions", "browser_plugins")
_SOFTWARE_TABLES = ("apps", "programs", "linux_packages")
_INSIGHTS = _ONE_ROW + _MANY_ROWS + _LIST_TABLES + _SOFTWARE_TABLES
_INSIGHT_IDS = ("system_id", "collection_time")
# Row keys naming a person (or a crash dump's memory) are dropped; a home-folder name inside a path becomes "~".
_ROW_DROP = frozenset(_INSIGHT_IDS + ("uid", "user_uuid", "username", "sid", "ssid", "bssid", "network_name",
                                      "registers", "stack_trace"))
_HOME = re.compile(r"([\\/](?:Users|home)[\\/])[^\\/]+", re.IGNORECASE)
# BitLocker (Win32_EncryptableVolume) codes as the agent's Get-BitLockerVolume words
_BL_PROTECTION = {0: "Off", 1: "On", 2: "Unknown"}
_BL_VOLUME = {0: "FullyDecrypted", 1: "FullyEncrypted", 2: "EncryptionInProgress", 3: "DecryptionInProgress",
              4: "EncryptionPaused", 5: "DecryptionPaused"}


def _sid(r: Dict[str, Any]) -> str:
    return str(r.get("_id") or r.get("id"))


def _system_to_device(r: Dict[str, Any], tables: Optional[Dict[str, Any]] = None,
                      software: Optional[Dict[str, Any]] = None) -> EndpointDevice:
    # remoteIP is the public / NAT address many systems share, so only a local interface address identifies the host
    ip = next((n.get("address") for n in r.get("networkInterfaces") or []
               if isinstance(n, dict) and n.get("family") == "IPv4" and not n.get("internal") and n.get("address")), None)
    seen = parse_ts(r["lastContact"]) if r.get("lastContact") else None
    sid = str(r.get("_id") or r.get("id"))
    rows = {t: (v or {}).get(sid) for t, v in (tables or {}).items() if v is not None}
    raw, reads = dict(r), {}
    insights = _insights_block(rows)
    if insights:
        raw["insights"] = insights
    if rows.get("bitlocker_info"):
        reads["bitlocker"] = [_bitlocker(v) for v in rows["bitlocker_info"]]
    if rows.get("patches"):
        reads["windows_update"] = _windows_update(rows["patches"])
    av = [p for p in rows.get("windows_security_products") or [] if str(p.get("type") or "").lower() == "antivirus"]
    if av:
        reads["security_products"] = {"antivirus": [
            {"name": p.get("name"), "enabled": str(p.get("state") or "").lower() == "on",
             "up_to_date": bool(p.get("signatures_up_to_date"))} for p in av]}
    nic = next((n for n in rows.get("interface_details") or []
                if n.get("mac") and n.get("physical_adapter") in (1, True, "1") and n.get("enabled") in (1, True, "1")),
               None) or next((n for n in rows.get("interface_details") or [] if n.get("mac")
                              and n.get("mac") != "00:00:00:00:00:00"), None)
    programs = None
    if software is not None:  # macOS apps, Windows programs, Linux packages: one list per system
        progs = [_program(t, p) for t in _SOFTWARE_TABLES for p in ((software.get(t) or {}).get(sid) or [])]
        programs = progs or None
        if progs:
            raw["insights"] = {**raw.get("insights", {}), "programs": len(progs)}
    dev = EndpointDevice(
        device_id=sid, host_name=r.get("hostname") or r.get("displayName"),
        ip_address=ip, mac_address=(nic or {}).get("mac") or None,
        serial_number=r.get("serialNumber") or (insights.get("system_info") or {}).get("hardware_serial") or None,
        os_name=" ".join(x for x in (r.get("os"), r.get("version")) if x) or None,
        agent_status="online" if r.get("active") else agent_status_from_last_seen(seen) or "offline",
        last_seen=seen, raw=raw)
    dev.software, dev.host_reads = programs, reads or None
    return dev


def _insights_block(rows: Dict[str, Any]) -> Dict[str, Any]:
    """System Insights rows of one system as raw["insights"]: one-row tables as a record, the rest as lists, with
    the counts / dates the asset fields read (patches, newest patch, volumes not protected, disks not encrypted)."""
    out: Dict[str, Any] = {}
    for t in _ONE_ROW:
        if rows.get(t):
            out[t] = {k: v for k, v in rows[t][0].items() if k not in _INSIGHT_IDS}
    for t in ("bitlocker_info", "disk_encryption", "windows_security_products"):
        if rows.get(t):
            out[t] = [_scrub(x) for x in rows[t]]
    sip = next((x for x in rows.get("sip_config") or [] if x.get("config_flag") == "sip"), None)
    if sip:
        out["sip_enabled"] = sip.get("enabled")
    if rows.get("bitlocker_info"):
        out["volumes_unprotected"] = sum(1 for v in rows["bitlocker_info"] if v.get("protection_status") != 1)
    if rows.get("disk_encryption"):
        out["disks_unencrypted"] = sum(1 for v in rows["disk_encryption"] if str(v.get("encrypted")) != "1")
    if rows.get("patches"):
        wu = _windows_update(rows["patches"])
        out["patches"] = {"count": wu["hotfix_count"], "last": wu["last_hotfix"], "last_installed": wu["last_installed"],
                          "days_since_last": wu["days_since_last_patch"]}
    out.update(_insight_counts(rows))
    for t in ("interface_details", "sip_config") + _LIST_TABLES:
        kept = [_scrub(x) for x in rows.get(t) or [] if t != "certificates" or not _user_cert(x)]
        if kept:
            out[t] = kept
    return out


def _scrub(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: _HOME.sub(r"\1~", v) if isinstance(v, str) else v for k, v in row.items() if k not in _ROW_DROP}


def _user_cert(c: Dict[str, Any]) -> bool:
    """A certificate in a person's own store / keychain (theirs, not the machine's)."""
    return bool(c.get("username") or c.get("sid") or _HOME.search(str(c.get("path") or "")))


def _epoch_or_ts(v: Any) -> Optional[datetime]:
    """osquery writes certificate dates as epoch seconds (text); an ISO time is read too."""
    try:
        return datetime.fromtimestamp(float(v), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        try:
            return parse_ts(v) if v else None
        except Exception:  # noqa: BLE001 - an unreadable date is not counted
            return None


def _flag(v: Any) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes")


def _insight_counts(rows: Dict[str, Any]) -> Dict[str, Any]:
    """Counts / flags the asset tab shows for the list tables (each counted only when its table was read)."""
    out: Dict[str, Any] = {}
    n = lambda t, keep=lambda x: True: sum(1 for x in rows[t] if keep(x))  # noqa: E731
    if rows.get("services") is not None:
        out["services_summary"] = {"count": n("services"),
                           "running": n("services", lambda x: str(x.get("status") or "").upper() == "RUNNING")}
    if rows.get("scheduled_tasks") is not None:
        out["scheduled_tasks_summary"] = {"count": n("scheduled_tasks"), "enabled": n("scheduled_tasks", lambda x: _flag(x.get("enabled")))}
    if rows.get("usb_devices") is not None:
        out["usb_summary"] = {"count": n("usb_devices"), "removable": n("usb_devices", lambda x: _flag(x.get("removable")))}
    if rows.get("certificates") is not None:
        now = datetime.now(timezone.utc)
        machine = [c for c in rows["certificates"] if not _user_cert(c)]
        ends = [_epoch_or_ts(c.get("not_valid_after")) for c in machine]
        out["certificates_summary"] = {"count": len(machine), "expired": sum(1 for e in ends if e and e < now),
                               "expiring_30d": sum(1 for e in ends if e and now <= e < now + timedelta(days=30)),
                               "self_signed": sum(1 for c in machine if _flag(c.get("self_signed")))}
    if any(rows.get(t) is not None for t in _EXTENSION_TABLES):
        out["browser_extensions"] = sum(len(rows.get(t) or []) for t in _EXTENSION_TABLES)
    for t in ("startup_items", "launchd", "mounts", "crashes", "python_packages", "appcompat_shims", "shared_folders",
              "shared_resources", "alf_exceptions", "etc_hosts", "managed_policies"):
        if rows.get(t) is not None:
            out[f"{t}_count"] = n(t)
    boot = next((d for d in rows.get("logical_drives") or [] if _flag(d.get("boot_partition"))), None)
    try:
        out["boot_drive_free_pct"] = round(100 * float(boot["free_space"]) / float(boot["size"]), 1)
    except (TypeError, ValueError, ZeroDivisionError, KeyError):
        pass
    return out


def _bitlocker(v: Dict[str, Any]) -> Dict[str, Any]:
    """A bitlocker_info row in the agent's Get-BitLockerVolume shape (platform_properties.bitlocker)."""
    return {"mount_point": v.get("drive_letter") or "", "protection_status": _BL_PROTECTION.get(v.get("protection_status"), "Unknown"),
            "volume_status": _BL_VOLUME.get(v.get("conversion_status"), str(v.get("conversion_status") or "")),
            "encryption_percentage": v.get("percentage_encrypted"), "encryption_method": v.get("encryption_method") or ""}


def _patch_date(text: Any) -> Optional[datetime]:
    """installed_on as Windows reports it ('4/12/2026' or '4/12/2026 12:00:00 AM'); None when unreadable."""
    for fmt in ("%m/%d/%Y", "%m/%d/%Y %I:%M:%S %p", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(text or "").strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _windows_update(patches: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The patches table in the agent's platform_properties.windows_update shape (Get-HotFix, newest first)."""
    rows = sorted(patches, key=lambda p: _patch_date(p.get("installed_on")) or datetime.min.replace(tzinfo=timezone.utc),
                  reverse=True)
    hf = [{"id": str(p.get("hotfix_id") or ""), "type": str(p.get("description") or ""),
           "installed": str(p.get("installed_on") or "")} for p in rows]
    last = _patch_date(rows[0].get("installed_on")) if rows else None
    return {"hotfix_count": len(hf), "last_hotfix": hf[0]["id"] if hf else "", "last_installed": hf[0]["installed"] if hf else "",
            "days_since_last_patch": (datetime.now(timezone.utc) - last).days if last else None,
            "recent_hotfixes": hf[:8], "installed_hotfixes": hf}


def _program(table: str, p: Dict[str, Any]) -> Dict[str, Any]:
    """A System Insights program row as the agent's inventory item."""
    if table == "apps":
        return {"name": p.get("display_name") or p.get("bundle_name") or p.get("name") or "",
                "version": p.get("bundle_short_version") or p.get("bundle_version") or None, "vendor": None,
                "source": "jumpcloud"}
    vendor = p.get("publisher") if table == "programs" else p.get("maintainer_or_vendor")
    return {"name": p.get("name") or "", "version": p.get("version") or None, "vendor": vendor or None,
            "source": "jumpcloud"}


def _to_event(row: Dict[str, Any]) -> SecurityEvent:
    etype = row.get("event_type") or "jumpcloud_event"
    failed = row.get("success") is False
    who = (row.get("initiated_by") or {}).get("username") or row.get("username") or "unknown"
    return SecurityEvent(
        source_event_id=str(row.get("id") or row.get("timestamp")),
        timestamp=parse_ts(row.get("timestamp")),
        severity="low" if failed else "info",
        rule_name=etype,
        affected_host=(row.get("system") or {}).get("hostname") if isinstance(row.get("system"), dict) else None,
        affected_ip=row.get("client_ip"),
        message=f"{who} — {etype}{' (failed)' if failed else ''}",
        raw=row,
        user=None if who == "unknown" else who,
        mfa=row["mfa"] if isinstance(row.get("mfa"), bool) else None,
        # initiated_by.type says whether an admin or an end user acted.
        privileged={"admin": True, "user": False}.get(str((row.get("initiated_by") or {}).get("type") or "")),
    )


META = ProviderMeta(
    provider="jumpcloud",
    label="JumpCloud",
    category="identity",
    description="Pull JumpCloud Directory Insights events (portal, SSO, LDAP, RADIUS and device "
                "logins, admin changes). Failed authentications surface as identity-risk evidence.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key", kind="password", required=True,
                      help_text="JumpCloud admin API key (Admin Portal → My API Key)."),
        ProviderField(key="org_id", label="Organization ID", kind="text", required=False,
                      is_credential=False, help_text="Only for multi-tenant (MSP) admin keys."),
    ],
    adapter_cls=JumpCloudAdapter,
    docs_url="https://docs.jumpcloud.com/api/insights/directory/1.0/index.html",
)
