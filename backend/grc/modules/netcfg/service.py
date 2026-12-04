"""Network config backup: pull each network device's running config over read-only SSH, mask secrets, keep one
version per distinct (normalised) content, detect changes, check them against Help Desk change tickets and the
compliance rules.

Devices = inventory assets classified firewall / router / switch that have an SSH login (netdev_ssh, else
linux_ssh) pointing at them. The vendor driver (netmon/drivers.py) picks the show command.
- A new version on a device that had one before is a config change: covered by an approved Help Desk change on the
  device's CI in the window since the previous backup -> "approved"; by an open (draft / pending) change ->
  "pending_approval"; else "unapproved" + a netmon alarm "Unapproved config change on X".
- Every failing compliance rule is one Vulnerability finding per device + rule (source "netcfg"), resolved when it
  passes; the asset is re-scored like db_health findings.
"""
from __future__ import annotations

import difflib
import hashlib
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from grc.modules.netmon import alarms, drivers

from . import rules

logger = logging.getLogger(__name__)

SOURCE = "netcfg"
SSH_TYPES = ("netdev_ssh", "linux_ssh")          # preference order
NETWORK_KINDS = ("firewall", "router", "switch")
APPROVED = ("approved", "scheduled", "in_progress", "review", "closed")
PENDING = ("draft", "pending_approval")
MAX_BYTES = 2_000_000

# ─── masking ─────────────────────────────────────────────────────────────────

MASK = "<masked>"
WELL_KNOWN = rules.WELL_KNOWN
_DEFAULT_COMMUNITIES = {"public", "private"}
_KEYWORDS = (r"encrypted-password|plaintext-password|pre-shared-key|pre-shared-secret|wpa2-pre-shared-key|psksecret|"
             r"authentication-key|auth-password|priv-password|key-string|private-key|password-encrypt|password|passwd|secret|community|"
             r"encrypted|phash|wpa-psk|md5|sha1|sha256|key")
_ENC = r"(?:[0-9]|ENC|cipher|irreversible-cipher|sha1|sha256|md5|ascii|hex|ascii-text|encrypted|simple|plain|plain-text|hidden|read|write)"
_SECRET = re.compile(rf"(?i)(?<!\w)((?:{_KEYWORDS})(?:[ \t]*[=:][ \t]*|[ \t]+)(?:{_ENC}[ \t]+)*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s;]+)")
_SNMPV3 = re.compile(r"(?i)\b((?:auth|priv)[ \t]+(?:md5|sha\S*|des|3des|aes)(?:[ \t]+\d+)?[ \t]+)(\S+)")
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)
# keyword followed by a word that is a setting, not a value: leave it ("password manager", "key chain", "secret 5 ..." handled by _ENC)
_NOT_VALUE = {"manager", "operator", "chain", "config-key", "generate", "exchange", "recovery", "encryption", "min-length",
              "policy", "complexity", "aging", "lockout", "history", "<masked>", WELL_KNOWN}


def _repl(m: re.Match) -> str:
    val = m.group(2)
    bare = val.strip("\"'")
    if bare.lower() in _NOT_VALUE or bare.startswith("<masked"):
        return m.group(0)
    if m.group(1).lower().startswith("community") and bare.lower() in _DEFAULT_COMMUNITIES:
        return m.group(1) + WELL_KNOWN
    return m.group(1) + MASK


def mask(text: str) -> str:
    """Replace passwords, secrets, keys and SNMP communities with <masked>. A well-known default community is kept
    recognisable as <masked:well-known> so the compliance rule still sees it; the value itself is never stored."""
    text = _PEM.sub(MASK, text)
    out, section = [], ""
    for line in text.split("\n"):
        s = line.strip()
        if re.match(r"^(config |/)\S", s):                      # FortiGate "config ..." / MikroTik "/snmp community"
            section = s.lower()
        elif s == "end":
            section = ""
        line = _SNMPV3.sub(lambda m: m.group(1) + MASK, line)
        if section in ("config system snmp community", "/snmp community") and re.search(r"\bname[ =]", s):
            line = re.sub(r"(\bname[ =]\s*)(\"[^\"]*\"|\S+)",
                          lambda m: m.group(1) + (WELL_KNOWN if m.group(2).strip('"').lower() in _DEFAULT_COMMUNITIES else MASK),
                          line)
        else:
            line = _SECRET.sub(_repl, line)
        out.append(line)
    return "\n".join(out)


# ─── normalisation ───────────────────────────────────────────────────────────

_VOLATILE = re.compile(r"(?i)^\s*(?:"
                       r"!\s*(?:last configuration change|nvram config last updated|no configuration change since|time:)"
                       r"|!\s*running configuration last done|building configuration|current configuration\s*:"
                       r"|ntp clock-period|## last (?:commit|changed)|#conf_file_ver=|# .* by routeros"
                       r"|!last configuration was (?:updated|saved)|!\s*generated on|cryptochecksum"
                       r").*$")


def normalise(text: str) -> str:
    """Drop lines that change without a config change (timestamps, clock drift, checksums), trailing spaces, CRs."""
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if not _VOLATILE.match(ln)]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n"


def digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()


def diff(a: str, b: str, a_name: str = "previous", b_name: str = "current") -> Dict[str, Any]:
    """Unified text plus aligned rows for a side-by-side view: {t: same|add|del|chg, a_no, a, b_no, b}."""
    al, bl = a.splitlines(), b.splitlines()
    rows: List[Dict[str, Any]] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, al, bl, autojunk=False).get_opcodes():
        if op == "equal":
            rows += [{"t": "same", "a_no": i + 1, "a": al[i], "b_no": j + 1, "b": bl[j]} for i, j in zip(range(i1, i2), range(j1, j2))]
            continue
        n = max(i2 - i1, j2 - j1)
        for k in range(n):
            i, j = i1 + k, j1 + k
            l, r = (al[i] if i < i2 else None), (bl[j] if j < j2 else None)
            rows.append({"t": "chg" if l is not None and r is not None else ("del" if l is not None else "add"),
                         "a_no": i + 1 if l is not None else None, "a": l, "b_no": j + 1 if r is not None else None, "b": r})
    lines = list(difflib.unified_diff(al, bl, a_name, b_name, lineterm="", n=3))
    added = sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---"))
    return {"diff": "\n".join(lines), "added": added, "removed": removed, "rows": rows}


_ERROR_OUTPUT = re.compile(r"(?im)^\s*(% ?invalid input|% ?unknown command|unknown command|syntax error|error: |"
                           r"command fail|invalid command|permission denied)")


def check_output(raw: str) -> None:
    if len(raw.strip()) < 40:
        raise RuntimeError("the device returned an empty configuration (does the login have enough privilege?)")
    if _ERROR_OUTPUT.search(raw[:500]):
        raise RuntimeError(f"the device rejected the command: {raw.strip().splitlines()[0][:200]}")


# ─── devices ─────────────────────────────────────────────────────────────────

def _host(conn, creds: Dict[str, Any]) -> Optional[str]:
    return creds.get("ssh_host") or conn.console_url


def ssh_logins(db: Session, tid: int) -> Dict[int, Tuple[Any, Dict[str, Any]]]:
    """asset_id -> (SSH login, credentials) for the logins whose host is an inventory asset."""
    from grc.models import IntegrationConnection
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from grc.modules.db_health.service import _asset_for
    out: Dict[int, Tuple[Any, Dict[str, Any]]] = {}
    for itype in SSH_TYPES:
        for conn in db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tid,
                                                           IntegrationConnection.integration_type == itype,
                                                           IntegrationConnection.is_active.is_(True)).order_by(IntegrationConnection.id):
            try:
                creds = resolve_credentials_for_connection(conn)
            except Exception:  # noqa: BLE001 - a broken login is reported on the device, not here
                logger.warning("netcfg: cannot read credentials of connection %s", conn.id)
                continue
            asset = _asset_for(db, tid, _host(conn, creds))
            if asset is not None and asset.id not in out:
                out[asset.id] = (conn, creds)
    return out


def network_assets(db: Session, tid: int) -> List[Any]:
    from grc.models import ITAsset
    from grc.modules.network_map.service import asset_kind
    return [a for a in db.query(ITAsset).filter(ITAsset.tenant_id == tid).order_by(ITAsset.name).all()
            if (a.status or "active").lower() not in ("decommissioned", "retired", "disposed") and asset_kind(a) in NETWORK_KINDS]


def driver_for(db: Session, tid: int, asset) -> drivers.Driver:
    """The SNMP poller's driver when it identified the device (sysObjectID), else the inventory text."""
    from grc.models import NetDeviceState
    st = (db.query(NetDeviceState).filter(NetDeviceState.tenant_id == tid, NetDeviceState.asset_id == asset.id)
          .order_by(NetDeviceState.polled_at.desc().nullslast()).first())
    if st is not None and st.driver in drivers.BY_KEY and st.driver != "generic":
        return drivers.BY_KEY[st.driver]
    return drivers.pick(None, None, asset.vendor or asset.manufacturer, asset.os_version, asset.name)


# ─── change approval ─────────────────────────────────────────────────────────

def change_ticket(db: Session, tid: int, asset_id: int, since: Optional[datetime], now: datetime) -> Tuple[str, Optional[str]]:
    """("approved" | "pending_approval" | "unapproved", ticket) for a change seen between `since` and `now`:
    a Help Desk change on the device's CI whose planned window overlaps that span (or, without a planned window,
    that was open during it)."""
    from grc.models import HDConfigurationItem, HDTicket
    since = since or now - timedelta(days=1)
    rows = (db.query(HDTicket).join(HDConfigurationItem, HDTicket.ci_id == HDConfigurationItem.id)
            .filter(HDTicket.tenant_id == tid, HDConfigurationItem.tenant_id == tid, HDTicket.process == "change",
                    HDConfigurationItem.ava_asset_id == asset_id).order_by(HDTicket.id.desc()).limit(200).all())
    best: Tuple[str, Optional[str]] = ("unapproved", None)
    for t in rows:
        start = t.planned_start or t.created_at or now
        end = t.planned_end or (t.updated_at if (t.approval_state or "") in ("closed",) else None) or now
        if start > now + timedelta(hours=1) or end < since - timedelta(hours=1):
            continue
        state = (t.approval_state or "").lower()
        if state in APPROVED:
            return "approved", str(t.id)
        if state in PENDING and best[1] is None:
            best = ("pending_approval", str(t.id))
    return best


# ─── findings ────────────────────────────────────────────────────────────────

def sync_findings(db: Session, tid: int, asset, results: List[Dict[str, Any]]) -> Dict[str, int]:
    """One finding per failing rule on this device; resolve the ones that pass now. Commits."""
    from grc.models import Vulnerability, VulnerabilityAssetLink
    from grc.modules.risk_posture.service import TERMINAL_VULN_STATUSES as CLOSED
    stats = {"created": 0, "updated": 0, "resolved": 0}
    prefix = f"NCF-{asset.id}-"
    existing = {v.vuln_id: v for v in db.query(Vulnerability).filter(
        Vulnerability.tenant_id == tid, Vulnerability.source == SOURCE, Vulnerability.vuln_id.like(prefix + "%")).all()}
    now = datetime.utcnow()
    for r in results:
        meta = rules.BY_KEY.get(r["rule"])
        if meta is None:
            continue
        vid = f"{prefix}{r['rule']}"[:50]
        v = existing.get(vid)
        if r["status"] == "fail":
            if v is None:
                v = Vulnerability(tenant_id=tid, vuln_id=vid, status="open", discovered_at=now, source=SOURCE,
                                  title=f"Config compliance: {meta.title} fails on {asset.name}"[:500], severity=meta.severity)
                db.add(v)
                db.flush()
                db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=asset.id, link_source=SOURCE, auto_linked=True))
                stats["created"] += 1
            else:
                if v.status in ("resolved", "remediated", "closed", "verified"):
                    v.status, v.resolved_at = "open", None
                stats["updated"] += 1
            v.severity = meta.severity
            v.description = (f"{meta.why} Seen in the running configuration of {asset.name} ({r.get('detail') or 'failed'})."
                             + (f" Benchmark: {meta.cis}." if meta.cis else ""))
            v.recommendation = meta.fix
            v.affected_component = f"network config: {meta.title}"[:255]
            v.affected_host = (asset.ip_address or asset.name or "")[:255] or None
            v.last_seen = now
        elif v is not None and (v.status or "open") not in CLOSED:
            v.status, v.resolved_at = "resolved", now
            v.resolution_notes = "The configuration now passes this rule."
            stats["resolved"] += 1
    db.commit()
    return stats


# ─── backup ──────────────────────────────────────────────────────────────────

def _device_row(db: Session, tid: int, asset_id: int):
    from grc.models import NetConfigDevice
    row = db.query(NetConfigDevice).filter(NetConfigDevice.tenant_id == tid, NetConfigDevice.asset_id == asset_id).first()
    if row is None:
        row = NetConfigDevice(tenant_id=tid, asset_id=asset_id)
        db.add(row)
    return row


def latest_version(db: Session, tid: int, asset_id: int):
    from grc.models import NetConfigVersion
    return (db.query(NetConfigVersion).filter(NetConfigVersion.tenant_id == tid, NetConfigVersion.asset_id == asset_id)
            .order_by(NetConfigVersion.id.desc()).first())


def _ssh_runner(conn, creds: Dict[str, Any]) -> Callable[[str], str]:
    """One read-only command over the host-OS health SSH client (paramiko, same host-key trust, SSRF guard)."""
    from grc.modules.db_health.os_checks import _Ssh
    ssh = _Ssh({**creds, "ssh_host": _host(conn, creds)})

    def run(cmd: str) -> str:
        try:
            return ssh.run(cmd)
        finally:
            ssh.close()
    return run


def store(db: Session, tid: int, asset, driver: drivers.Driver, raw: str, trigger: str = "schedule",
          now: Optional[datetime] = None) -> Dict[str, Any]:
    """Mask + normalise one pulled config; new version only when the content changed; change approval, alarm,
    compliance and findings. Commits."""
    from grc.models import NetConfigVersion
    now = now or datetime.utcnow()
    content = normalise(mask(raw[:MAX_BYTES]))
    h = digest(content)
    dev = _device_row(db, tid, asset.id)
    prev = latest_version(db, tid, asset.id)
    since = dev.last_ok_at
    dev.driver, dev.last_attempt_at, dev.last_ok_at, dev.last_error = driver.key, now, now, None
    results = rules.evaluate(content, driver.key)
    if prev is not None and prev.sha256 == h:
        prev.compliance, prev.score = results, rules.score(results)     # rules may have changed since
        db.commit()
        sync_findings(db, tid, asset, results)
        return {"asset_id": asset.id, "changed": False, "version_id": prev.id, "score": prev.score}
    d = diff(prev.content, content) if prev is not None else {"added": None, "removed": None}
    v = NetConfigVersion(tenant_id=tid, asset_id=asset.id, driver=driver.key, captured_at=now, content=content, sha256=h,
                         lines=content.count("\n"), added=d["added"], removed=d["removed"], compliance=results,
                         score=rules.score(results), trigger=trigger, change="baseline")
    db.add(v)
    db.flush()
    if prev is not None:
        v.change, v.ticket = change_ticket(db, tid, asset.id, since or prev.captured_at, now)
        dev.last_change_at = now
        if v.change == "unapproved":
            a = alarms.raise_alarm(db, tid, f"cfgchange:a{asset.id}", kind="config_change", source="poll", severity="major",
                                   title=f"Unapproved config change on {asset.name}", asset_id=asset.id, now=now,
                                   detail={"version_id": v.id, "added": d["added"], "removed": d["removed"]})
            v.alarm_id = a.id
    db.commit()
    sync_findings(db, tid, asset, results)
    return {"asset_id": asset.id, "changed": prev is not None, "version_id": v.id, "change": v.change, "score": v.score}


def backup_asset(db: Session, tid: int, asset, login: Optional[Tuple[Any, Dict[str, Any]]], trigger: str = "schedule",
                 runner: Optional[Callable[[str], str]] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Pull and store one device's running config. Device-side failures are recorded on the device, never raised."""
    now = now or datetime.utcnow()
    driver = driver_for(db, tid, asset)
    dev = _device_row(db, tid, asset.id)
    dev.connection_id = login[0].id if login else None
    try:
        if not driver.backup:
            raise RuntimeError(f"no config backup command for {driver.label} devices yet")
        if runner is None:
            if login is None:
                raise RuntimeError("no SSH login for this device: add one in Integrations (network device SSH)")
            runner = _ssh_runner(*login)
        raw = runner(driver.backup)
        check_output(raw)
    except Exception as exc:  # noqa: BLE001 - unreachable / auth / rejected command: shown on the device row
        dev.driver, dev.last_attempt_at, dev.last_error = driver.key, now, str(exc)[:500]
        db.commit()
        return {"asset_id": asset.id, "ok": False, "error": dev.last_error}
    return {"ok": True, **store(db, tid, asset, driver, raw, trigger, now)}


def backup_tenant(db: Session, tid: int, trigger: str = "schedule") -> Dict[str, Any]:
    logins = ssh_logins(db, tid)
    out = [backup_asset(db, tid, a, logins[a.id], trigger) for a in network_assets(db, tid) if a.id in logins]
    return {"devices": len(out), "failed": sum(not r["ok"] for r in out),
            "changed": sum(1 for r in out if r.get("changed"))}
