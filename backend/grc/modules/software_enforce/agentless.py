"""Software enforcement on PCs without the CAIVA agent, through their agentless login (WinRM / SSH).

The same result as the agent (owner rule: agent result = agentless result), by the same rules: the server runs one of
the two shipped on-PC scripts (scripts/windows.ps1, scripts/linux.sh, pinned by SHA-256 below) with this PC's own
recorded item. On the PC the script re-checks that every recorded folder / package is still there, acts only inside
them, never in a system or shared folder, on a link or a security tool, and prints one result line.

One method per PC: a PC with an active agent is never logged in to (deep_collect.agent_managed). Each action row is
signed when it is asked (signing.agentless_message); the runner checks that signature before it logs in, so a database
write alone cannot make the server stop or block a program. Runs on the shared agentless workers (2 at a time).

Kinds: "preview" and "stop" as the agent; "keep" (stop + no right to run, on Windows also no network, for the
files of its own install folders, as the agent's keep stopped) and "unkeep" (put back exactly what "keep" recorded). The agent re-applies keep stopped every 5
minutes; an agentless PC is re-applied at each agentless read of it (after_read) and whenever the decision changes.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from . import signing, targets
from .models import SoftwareAction, SoftwareBlock

logger = logging.getLogger(__name__)

SCRIPTS = Path(__file__).with_name("scripts")
PINNED = {"windows.ps1": "a3e49cf25668eb204ae8269382f4191ff10a788fdd93de2e1fa1ea1ab37cf68a",
          "linux.sh": "5eed678421fe3387869d63f6ef2713536fac0dc1f9260e2e4d7bf1ae5140f821"}   # SHA-256 of each shipped script; a test checks them
RULE_PREFIX = "CAIVA-AI-Block-"                 # = the agent's blockRulePrefix (agent/ai_block.go): one name, renamed by the bank build
KINDS = ("preview", "stop", "keep", "unkeep", "browser", "uninstall")
JOB_KIND = "enforce"                             # services/agentless_jobs workers: 2 at a time
TIMEOUT = 180
UNINSTALL_TIMEOUT = 15 * 60   # the uninstaller may take up to 10 minutes, then the check up to 2
EXPIRES = timedelta(hours=24)
MAX_APPLIED = 400

NO_LOGIN = ("No CAIVA agent, and no agentless login (WinRM / SSH) covers this PC. Add one in Discovery > Logins, or "
            "install the agent.")
NO_TRANSPORT = "No CAIVA agent, and it is not known whether this PC is Windows or Linux, so no login can be chosen."
AGENTLESS_AI = ("This PC has no CAIVA agent. Reject the tool's program in this PC's Software list instead: CAIVA acts "
                "there through the agentless login.")
NOW_AGENT = "Not run: this PC now has the CAIVA agent. Ask again and the agent acts."
BAD_SIG = "Not run: the action's signature does not check out (it was not made by this server)."
BAD_PATH = "Not done: a recorded install folder or package name has a line break in it."
NO_RESULT = "The PC gave no result (the login worked, but the script did not finish)."

_RULE_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
_states = ("done", "partly", "not_found", "changed", "refused", "needs_admin", "not_supported", "failed")


def script(name: str) -> str:
    """The shipped on-PC script, only if it is byte for byte the pinned one."""
    data = (SCRIPTS / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != PINNED[name]:
        raise RuntimeError(f"the on-PC script {name} is not the shipped one")
    return data.decode("utf-8")


def rule_name(target_key: str) -> str:
    """The firewall rule name, as the agent names its sw_block rules (blockRuleName of the block key)."""
    bk = targets.block_key(target_key).lower()
    return RULE_PREFIX + "".join(c if c in _RULE_CHARS else "-" for c in bk)


# ─── which method a PC uses ──────────────────────────────────────────────────

def method(db: Session, host) -> Tuple[Optional[str], Optional[str], Any, Optional[str]]:
    """(via, transport, login profile, reason). via "agent" when an active agent keeps this PC (never logged in to);
    "agentless" with the login to use; None with the reason."""
    from grc.modules.asset_discovery.services import deep_collect as dc
    if dc.agent_managed(host):
        return "agent", None, None, None
    transport = dc._transport_for_host(host, None)
    if transport is None:
        return None, None, None, NO_TRANSPORT
    profile = dc.credential_for_asset(db, host, transport)
    if profile is None or not host.ip_address:
        return None, transport, None, NO_LOGIN
    return "agentless", transport, profile, None


# ─── what is sent ────────────────────────────────────────────────────────────

def notice_text(name: str) -> str:
    return f"{name}: this app was blocked by your IT department."   # = agent/ai_notice.go noticeText


def win_input(kind: str, snap: Dict[str, Any], key: str, applied: List[str]) -> str:
    body = {"kind": kind, "name": snap.get("name") or "", "publisher": snap.get("publisher") or "",
            "locations": snap.get("locations") or [], "rule": rule_name(key), "applied": applied[:MAX_APPLIED],
            "notice": notice_text(snap.get("name") or ""), "prefix": RULE_PREFIX, "values": snap.get("values") or [],
            "expect": snap.get("expect") or ""}
    return base64.b64encode(json.dumps(body).encode()).decode()


def linux_input(kind: str, snap: Dict[str, Any], applied: List[str]) -> str:
    b = lambda v: base64.b64encode(str(v).encode()).decode()  # noqa: E731
    lines = [f"kind={kind}", f"name={b(snap.get('name') or '')}", f"publisher={b(snap.get('publisher') or '')}",
             f"notice={b(notice_text(snap.get('name') or ''))}"]
    lines += [f"loc={b(x)}" for x in snap.get("locations") or []]
    lines += [f"pkg={b(x)}" for x in snap.get("packages") or []]
    lines += [f"applied={b(x)}" for x in applied[:MAX_APPLIED]]
    lines += [f"prefix={b(RULE_PREFIX)}"]
    if snap.get("expect"):
        lines += [f"expect={b(snap['expect'])}"]
    lines += [f"{v['kind']}={b(v['value'])}" for v in snap.get("values") or []
              if v.get("kind") in ("extension", "domain")]
    return base64.b64encode("\n".join(lines).encode()).decode()


def run_windows(creds: Dict[str, Any], payload: str, timeout: int = TIMEOUT) -> str:
    """Run windows.ps1 over WinRM. The script goes in on standard input (no command-line length limit), as one line
    that decodes it; the only values in it are base64."""
    import winrm  # type: ignore
    body = base64.b64encode(script("windows.ps1").lstrip("\ufeff").encode("utf-8")).decode()   # a BOM breaks iex
    line = (f"$CaivaIn='{payload}'; "
            f"iex ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{body}')))\r\n")
    session = winrm.Session(creds["winrm_endpoint"], auth=(creds["winrm_username"], creds["winrm_password"]),
                            transport=(creds.get("winrm_transport") or "ntlm").lower(),
                            server_cert_validation=(creds.get("winrm_server_cert_validation") or "validate").lower(),
                            read_timeout_sec=timeout + 30, operation_timeout_sec=timeout)
    p = session.protocol
    shell = p.open_shell()
    try:
        cmd = p.run_command(shell, "powershell.exe", ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                                      "-Command", "-"])
        try:
            p.send_command_input(shell, cmd, line, end=True)
            out, _err, _code = p.get_command_output(shell, cmd)
        finally:
            p.cleanup_command(shell, cmd)
    finally:
        p.close_shell(shell)
    return (out or b"").decode("utf-8", errors="replace")


def run_linux(creds: Dict[str, Any], payload: str, timeout: int = TIMEOUT) -> str:
    """Run linux.sh over SSH, as root when the login has passwordless sudo (else the script answers needs_admin)."""
    from grc.modules.compliance_plugins.services.agentless_inventory import _ssh_client, with_sudo
    text = f"CAIVA_IN='{payload}'\n" + script("linux.sh")
    client = _ssh_client(creds, 30)
    try:
        _in, out, _err = client.exec_command(with_sudo(text), timeout=timeout)
        return out.read().decode("utf-8", errors="replace")
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def parse(text: str) -> Dict[str, Any]:
    """The script's result line, checked; a missing or broken one is "failed"."""
    line = next((ln for ln in reversed((text or "").splitlines()) if ln.startswith("CAIVA_RESULT:")), None)
    try:
        raw = json.loads(line[len("CAIVA_RESULT:"):]) if line else None
    except ValueError:
        raw = None
    if not isinstance(raw, dict) or raw.get("state") not in _states:
        return {"state": "failed", "detail": NO_RESULT}
    lst = lambda v: [str(x) for x in (v if isinstance(v, list) else [v] if v else []) if x]  # noqa: E731 (PS: one item = no list)
    raw["files"], raw["programs"], raw["applied"] = lst(raw.get("files")), lst(raw.get("programs")), lst(raw.get("applied"))
    procs = raw.get("processes")
    raw["processes"] = [p for p in (procs if isinstance(procs, list) else [procs] if procs else []) if isinstance(p, dict)]
    raw["programs"] = [p.replace("\\", "/").rsplit("/", 1)[-1] for p in raw["programs"]]
    vals = raw.get("values")
    raw["values"] = [v for v in (vals if isinstance(vals, list) else [vals] if vals else []) if isinstance(v, dict)]
    return raw


# ─── queue and run ───────────────────────────────────────────────────────────

def sign_row(row: SoftwareAction) -> None:
    row.sig = signing.sign(signing.agentless_message(row.id, row.tenant_id, row.asset_id, row.kind, row.target_type,
                                                     row.target_key, row.target or "", signing.ts(row.expires_at)))


def _sig_ok(row: SoftwareAction) -> bool:
    return bool(row.sig) and signing.verify(row.sig, signing.agentless_message(
        row.id, row.tenant_id, row.asset_id, row.kind, row.target_type, row.target_key, row.target or "",
        signing.ts(row.expires_at)))


def submit(db: Session, ids: List[int]) -> None:
    from grc.services.agentless_jobs import submit as _submit
    bind = db.get_bind()
    for i in ids:
        _submit(JOB_KIND, i, run_action, bind, i)


def queue(db: Session, tenant_id: int, host, kind: str, snap: Dict[str, Any], key: str, name: str,
          user_id: Optional[int] = None) -> Optional[SoftwareAction]:
    """One signed agentless keep / unkeep row (the caller commits, then submits). None if one is already open."""
    open_row = (db.query(SoftwareAction.id).filter(SoftwareAction.tenant_id == tenant_id, SoftwareAction.asset_id == host.id,
                                                   SoftwareAction.target_key == key, SoftwareAction.kind == kind,
                                                   SoftwareAction.state.in_(("queued", "sent"))).first())
    if open_row is not None:
        return None
    now = datetime.utcnow()
    row = SoftwareAction(tenant_id=tenant_id, asset_id=host.id, target_type="software", target_key=key,
                         target_name=name[:255], target=targets.canonical(snap), kind=kind, via="agentless",
                         state="queued", requested_by=user_id, requested_at=now, expires_at=now + EXPIRES)
    db.add(row)
    db.flush()
    sign_row(row)
    return row


def run_action(bind, action_id: int) -> None:
    """Run one queued agentless action in its own session. Never raises (the worker logs)."""
    from grc.models import ITAsset
    from grc.modules.asset_discovery.services import deep_collect as dc
    from . import actions
    db = Session(bind=bind, expire_on_commit=False)
    try:
        row = db.get(SoftwareAction, action_id)
        if row is None or row.state != "queued" or row.via != "agentless":
            return
        now = datetime.utcnow()
        if row.expires_at <= now:
            row.state, row.detail, row.finished_at = "expired", actions.EXPIRED, now
            db.commit()
            return
        if not _sig_ok(row):
            row.state, row.detail, row.finished_at = "refused", BAD_SIG, now
            db.commit()
            return
        host = db.query(ITAsset).filter(ITAsset.id == row.asset_id, ITAsset.tenant_id == row.tenant_id).first()
        via, transport, profile, why = method(db, host) if host is not None else (None, None, None, NO_LOGIN)
        if via == "agent":
            row.state, row.detail, row.finished_at = "cancelled", NOW_AGENT, now
            db.commit()
            return
        if row.kind not in ("unkeep", "browser") and not actions.still_wanted(db, row):
            row.state, row.detail, row.finished_at = "cancelled", actions.CANCELLED, now
            db.commit()
            return
        if via is None:
            row.state, row.detail, row.finished_at = "not_supported", why, now
            db.commit()
            return
        snap = json.loads(row.target or "{}")
        if any("\n" in str(v) or "\r" in str(v) for v in (snap.get("locations") or []) + (snap.get("packages") or [])):
            row.state, row.detail, row.finished_at = "refused", BAD_PATH, now
            db.commit()
            return
        block = _block(db, row)
        applied = list(block.applied or []) if block is not None else []
        creds = dc._credentials_dict(profile, host.ip_address, transport)
        row.state, row.sent_at = "sent", now
        db.commit()                                     # no transaction held while logged in to the PC
        wait = UNINSTALL_TIMEOUT if row.kind == "uninstall" else TIMEOUT
        try:
            if transport == "windows":
                text = run_windows(creds, win_input(row.kind, snap, row.target_key, applied), wait)
            else:
                text = run_linux(creds, linux_input(row.kind, snap, applied), wait)
            res = parse(text)
        except Exception as exc:  # noqa: BLE001 - a login or network failure is the action's result
            res = {"state": "failed", "detail": f"Could not log in to the PC or run the script: {dc.classify_collect_error(exc)}"}
        actions.store_result(db, row, res, host.host_name or host.name or f"asset #{host.id}")
        if row.kind in ("keep", "unkeep"):
            _store_block(db, row, res, snap)
        elif row.kind == "browser" and res.get("state") in ("done", "partly"):
            from .browser import store_results
            store_results(db, row.tenant_id, row.asset_id, res.get("values") or [], "agentless")
        elif row.kind == "browser":
            from .browser import store_results, KIND, type_of, value_of, wanted_keys
            store_results(db, row.tenant_id, row.asset_id, [
                {"kind": KIND[type_of(k)], "value": value_of(k), "state": "needs_admin" if res["state"] == "needs_admin"
                 else "failed", "detail": res.get("detail")} for k in wanted_keys(db, row.tenant_id, row.asset_id)],
                "agentless")
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("software_enforce: agentless action %s failed", action_id, exc_info=True)
    finally:
        db.close()


def _block(db: Session, row: SoftwareAction) -> Optional[SoftwareBlock]:
    return (db.query(SoftwareBlock).filter(SoftwareBlock.tenant_id == row.tenant_id, SoftwareBlock.asset_id == row.asset_id,
                                           SoftwareBlock.target_key == row.target_key).first())


_BLOCK_STATE = {"done": "blocked", "partly": "blocked", "not_found": "not_found", "needs_admin": "needs_admin",
                "not_supported": "not_supported"}


def _store_block(db: Session, row: SoftwareAction, res: Dict[str, Any], snap: Dict[str, Any]) -> None:
    """The PC's keep-stopped state after an agentless keep / unkeep, with what was changed (to put it back exactly)."""
    b = _block(db, row)
    if b is None:
        b = SoftwareBlock(tenant_id=row.tenant_id, asset_id=row.asset_id, target_key=row.target_key)
        db.add(b)
    st = res.get("state")
    if row.kind == "keep":
        b.state = _BLOCK_STATE.get(st, "failed")
        if st in ("done", "partly"):
            b.applied, b.target = res.get("applied", [])[:MAX_APPLIED], row.target
    else:
        left = res.get("applied", [])[:MAX_APPLIED] if st in ("done", "partly") else (b.applied or [])
        b.state = "unblocked" if st == "done" else "needs_admin" if st == "needs_admin" else "failed"
        b.applied = left
    b.detail = str(res.get("detail") or "").strip()[:500] or None
    b.programs = signing.file_names(res.get("programs"))
    b.via, b.updated_at = "agentless", datetime.utcnow()


# ─── standing keep stopped on agentless PCs ──────────────────────────────────

def sync_keep(db: Session, tenant_id: int, key: Optional[str] = None, asset_id: Optional[int] = None,
              user_id: Optional[int] = None) -> List[int]:
    """Queue keep for every agentless PC (or one) where the item is rejected and kept stopped, and unkeep where
    CAIVA kept it stopped but it no longer should be. Commits; returns the queued ids (already submitted)."""
    from grc.models import ITAsset
    from . import decisions
    from .protected import why_protected
    if signing.private_key() is None:
        return []
    from .browser import is_browser_key
    rows = decisions._rows(db, tenant_id, [key] if key else None)
    keys = sorted({r.target_key for r in rows if not is_browser_key(r.target_key)})
    settings = decisions._tenant_settings(db, tenant_id)
    hosts: Dict[int, Any] = {}
    queued: List[SoftwareAction] = []
    for k in keys:
        name, _, pub = k.partition("|")
        for host, snap in targets.pcs_with(db, tenant_id, "software", k, [asset_id] if asset_id is not None else None):
            d = decisions.effective(rows, k, host.id)
            if d is None or d.status != "rejected" or not d.keep_stopped:
                continue
            if not (snap["locations"] or snap["packages"]) or why_protected(snap["name"], snap["publisher"], snap["locations"], settings):
                continue
            if host.id not in hosts:
                hosts[host.id] = method(db, host)[0]
            if hosts[host.id] != "agentless":
                continue
            r = queue(db, tenant_id, host, "keep", snap, k, snap["name"], user_id)
            if r is not None:
                queued.append(r)
    # undo where it is no longer wanted (allowed again, no longer kept stopped, or now protected)
    q = db.query(SoftwareBlock).filter(SoftwareBlock.tenant_id == tenant_id, SoftwareBlock.via == "agentless",
                                       SoftwareBlock.state.in_(("blocked", "failed", "needs_admin")))
    if key:
        q = q.filter(SoftwareBlock.target_key == key)
    if asset_id is not None:
        q = q.filter(SoftwareBlock.asset_id == asset_id)
    all_rows = decisions._rows(db, tenant_id)
    for b in q.all():
        if is_browser_key(b.target_key):
            continue
        d = decisions.effective(all_rows, b.target_key, b.asset_id)
        snap = json.loads(b.target or "{}")
        protected = snap and why_protected(snap.get("name") or "", snap.get("publisher"), snap.get("locations") or [], settings)
        if d is not None and d.status == "rejected" and d.keep_stopped and not protected:
            continue
        if not b.applied or not snap:
            b.state, b.detail, b.updated_at = "unblocked", None, datetime.utcnow()
            continue
        host = db.get(ITAsset, b.asset_id)
        if host is not None:
            r = queue(db, tenant_id, host, "unkeep", snap, b.target_key, snap.get("name") or b.target_key, user_id)
            if r is not None:
                queued.append(r)
    db.commit()
    ids = [r.id for r in queued]
    submit(db, ids)
    return ids


def start_after_read(db: Session, host) -> None:
    """Called at the end of an agentless read of a PC: queue the keep-stopped re-apply (on the enforce workers, after
    the read's own transaction) when the tenant keeps anything stopped or CAIVA changed anything on this PC."""
    from .models import SoftwareDecision
    wanted = db.query(SoftwareDecision.id).filter(SoftwareDecision.tenant_id == host.tenant_id,
                                                  SoftwareDecision.keep_stopped.is_(True)).first()
    changed = db.query(SoftwareBlock.id).filter(SoftwareBlock.tenant_id == host.tenant_id,
                                                SoftwareBlock.asset_id == host.id, SoftwareBlock.via == "agentless").first()
    if wanted is None and changed is None:
        return
    from grc.services.agentless_jobs import submit as _submit
    _submit(JOB_KIND, ("keep", host.id), after_read, db.get_bind(), host.tenant_id, host.id)


def after_read(bind, tenant_id: int, asset_id: int) -> None:
    """After an agentless read of a PC: re-apply its keep-stopped items and its browser list (the agent does this
    every 5 minutes)."""
    from .browser import sync_agentless
    db = Session(bind=bind, expire_on_commit=False)
    try:
        sync_keep(db, tenant_id, asset_id=asset_id)
        sync_agentless(db, tenant_id, asset_id)
    except Exception:  # noqa: BLE001 - never fails the read
        db.rollback()
        logger.info("software_enforce: keep re-apply after a read failed for asset %s", asset_id, exc_info=True)
    finally:
        db.close()
