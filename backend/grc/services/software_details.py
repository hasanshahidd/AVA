"""The in-depth read of every installed program on a host (agent 1.3.6+ agent/details/*, and the credentialed scan
running the same files): one shape per program whatever the OS, kept on the host in grc_it_assets.software_details_json
(not in the asset list payload), keyed by the program's lower-case name as the host's software list names it.

Per program: files (executables: version, signature, signer), running (processes), ports, services, autostart, tasks,
file_types, folders (path, kind, entries, items, configs[{file, text}]). Config text arrives with secrets masked by the
host; it is masked again here before it is stored, so nothing unmasked is ever kept.
"""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

MAX_PROGRAMS = 5000
MAX_TEXT = 3000

_SECRET_KV = re.compile(
    r"""(?<![\w:/.\-])((?:"|')?[\w.\-]*(?:pass(?:word|wd)?|pwd|secret|token|api[_\-]?key|apikey|private[_\-]?key|"""
    r"""access[_\-]?key|credential|auth|session|cookie|conn(?:ection)?[_\-]?string)[\w.\-]*(?:"|')?\s*[:=]\s*)"""
    r"""("[^"]*"|'[^']*'|[^\s,;}<]+)""", re.I | re.M)
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{12,}")
_URL_PASS = re.compile(r"(://[^:/\s]+:)[^@\s]+@")
_OPAQUE = re.compile(r"(?=[A-Za-z0-9+/_\-]*\d)(?=[A-Za-z0-9+/_\-]*[A-Za-z])[A-Za-z0-9+/_\-]{40,}={0,2}")


def redact(text: str) -> str:
    """Every secret value in a config text replaced by *** (the same rules as the host scripts)."""
    t = _PEM.sub("-----PRIVATE KEY ***-----", text or "")
    t = _BEARER.sub(r"\1***", t)       # first: "Authorization: Bearer x" must not leave x
    t = _SECRET_KV.sub(lambda m: m.group(1) + '"***"', t)
    t = _URL_PASS.sub(r"\1***@", t)
    return _OPAQUE.sub("***", t)[:MAX_TEXT + 2]


def _cfg(c: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: c.get(k) for k in ("file", "size_kb", "modified") if c.get(k) not in (None, "")}
    if c.get("text"):
        out["text"] = redact(str(c["text"]))
    return out


MAX_ICON = 32768


def clean_icon(b64: Any) -> Optional[str]:
    """A program icon from the host as a safe PNG (base64): decoded, re-encoded by Pillow (pixels only, no metadata,
    at most 64x64), or None for anything that is not an image."""
    if not isinstance(b64, str) or not b64 or len(b64) > MAX_ICON * 2:
        return None
    try:
        import io
        from PIL import Image
        raw = base64.b64decode(b64, validate=True)
        if len(raw) > MAX_ICON:
            return None
        im = Image.open(io.BytesIO(raw))
        if im.format not in ("PNG", "ICO", "BMP"):
            return None
        im = im.convert("RGBA")
        im.thumbnail((64, 64))
        out = io.BytesIO()
        im.save(out, format="PNG", optimize=True)
        return base64.b64encode(out.getvalue()).decode()
    except Exception:  # noqa: BLE001 - a bad icon is dropped, never fatal
        return None


def icon_src(d: Optional[Dict[str, Any]]) -> Optional[str]:
    return f"data:image/png;base64,{d['icon']}" if d and d.get("icon") else None


def _clean(p: Dict[str, Any]) -> Dict[str, Any]:
    """A program as stored: config text masked again, icon re-encoded, empty sections dropped."""
    p = dict(p)
    p["icon"] = clean_icon(p.get("icon"))
    p["folders"] = [{**f, "configs": [_cfg(c) for c in (f.get("configs") or []) if isinstance(c, dict)]}
                    for f in (p.get("folders") or []) if isinstance(f, dict)]
    return {k: v for k, v in p.items() if v not in (None, "", [], {})}


def _as_list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else ([] if v in (None, "") else [v])


def parse_windows(raw: str) -> Dict[str, Dict[str, Any]]:
    data = json.loads((raw or "").lstrip("\ufeff") or "[]")
    out: Dict[str, Dict[str, Any]] = {}
    for p in _as_list(data):
        if isinstance(p, dict) and p.get("name"):
            for k in ("files", "running", "ports", "services", "autostart", "tasks", "file_types", "folders", "components"):
                if k in p:
                    p[k] = _as_list(p[k])          # PowerShell writes a one-item array as the item
            for f in p.get("folders") or []:
                if isinstance(f, dict):
                    f["items"] = _as_list(f.get("items")); f["configs"] = _as_list(f.get("configs"))
            out.setdefault(str(p["name"]).strip().lower(), p)
    return out


def _b64(s: str) -> str:
    try:
        return base64.b64decode(s or "").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - a malformed line is skipped, never fatal
        return ""


def _folder(path: str, kind: str) -> Dict[str, Any]:
    return {"path": path, "kind": kind, "items": [], "configs": []}


def parse_unix(raw: str, os_key: str) -> Dict[str, Dict[str, Any]]:
    """The tagged lines of details/linux.sh or details/macos.sh, joined per package / app."""
    ports: Dict[str, List[int]] = {}
    procs: List[tuple] = []
    unit_state: Dict[str, str] = {}
    active: set = set()
    launch: List[tuple] = []
    progs: Dict[str, Dict[str, Any]] = {}
    sig: Dict[str, tuple] = {}

    def prog(name: str) -> Dict[str, Any]:
        return progs.setdefault(name, {"name": name, "files": [], "folders": [], "services": [], "file_types": [], "_bins": [], "_units": []})

    def folder(p: Dict[str, Any], path: str, kind: str) -> Dict[str, Any]:
        for f in p["folders"]:
            if f["path"] == path:
                return f
        f = _folder(path, kind)
        p["folders"].append(f)
        return f

    for line in (raw or "").splitlines():
        c = line.rstrip("\r").split("\t")
        tag = c[0]
        if tag == "LST" and len(c) >= 3 and c[2].isdigit():
            ports.setdefault(c[1], []).append(int(c[2]))
        elif tag == "PROC" and len(c) >= 3:
            procs.append((c[1], c[2]))
        elif tag == "UNIT" and len(c) >= 3:
            unit_state[c[1]] = c[2]
        elif tag == "ACT" and len(c) >= 2:
            active.add(c[1])
        elif tag == "LAUNCH" and len(c) >= 3:
            launch.append((c[1], c[2]))
        elif tag == "F" and len(c) >= 4:
            p = prog(c[1])
            if c[2] == "bin":
                p["_bins"].append(c[3]); p["files"].append({"file": c[3]})
            elif c[2] == "unit":
                p["_units"].append(c[3].rsplit("/", 1)[-1])
            elif c[2] == "desktop":
                p["file_types"].append(c[3].rsplit("/", 1)[-1])
            elif c[2] == "etc":
                folder(p, "/etc", "config")["items"].append({"name": c[3][5:]})
        elif tag == "ICON" and len(c) >= 3:
            prog(c[1])["icon"] = c[2]
        elif tag == "APP" and len(c) >= 5:
            p = prog(c[1])
            p.update({"install_location": c[2], "bundle_id": c[3], "version": c[4]})
            p["_bins"].append(c[2] + "/")
        elif tag == "SIG" and len(c) >= 3:
            sig[c[1]] = (c[2], c[3] if len(c) > 3 else "")
        elif tag == "EXT" and len(c) >= 3:
            prog(c[1])["file_types"].append(c[2])
        elif tag == "DIR" and len(c) >= 4:
            f = folder(prog(c[1]), c[2], "data")
            f["entries"] = int(c[3]) if c[3].strip().isdigit() else None
        elif tag == "ITEM" and len(c) >= 4:
            f = folder(prog(c[1]), c[2], "data")
            if len(f["items"]) < 25:
                f["items"].append({"name": c[3]})
        elif tag == "CFG" and len(c) >= 5:
            path = c[2]
            d = path.rsplit("/", 1)[0] or "/"
            p = prog(c[1])
            f = next((x for x in p["folders"] if path.startswith(x["path"].rstrip("/") + "/")), None) or folder(p, d, "config")
            cfg = {"file": path[len(f["path"].rstrip("/")) + 1:], "size_kb": int(c[3]) if c[3].isdigit() else None, "modified": c[4]}
            text = _b64(c[5]) if len(c) > 5 else ""
            if text:
                cfg["text"] = text
            f["configs"].append(cfg)

    for name, p in progs.items():
        bins = p.pop("_bins")
        mine = [(pid, exe) for pid, exe in procs if any(exe == b or (b.endswith("/") and exe.startswith(b)) for b in bins)]
        p["running"] = [{"name": exe.rsplit("/", 1)[-1], "pid": int(pid) if pid.isdigit() else pid, "path": exe} for pid, exe in mine]
        p["ports"] = sorted({x for pid, _ in mine for x in ports.get(pid, [])})
        p["services"] = [{"name": u, "start_mode": unit_state.get(u, ""), "state": "running" if u in active else "stopped"}
                         for u in dict.fromkeys(p.pop("_units"))]
        if p.get("install_location") in sig:
            signer, team = sig[p["install_location"]]
            p["files"] = [{"file": p["install_location"].rsplit("/", 1)[-1], "version": p.get("version"),
                           "signature": "Valid" if signer else "NotSigned", "signer": signer, "team": team}]
        root = (p.get("install_location") or "").rstrip("/") + "/"
        p["autostart"] = [{"entry": pl.rsplit("/", 1)[-1], "command": prg, "key": pl} for pl, prg in launch
                          if root != "/" and prg.startswith(root)]
    return progs


def parse(os_key: str, raw: str) -> Dict[str, Dict[str, Any]]:
    os_key = (os_key or "").lower()
    progs = parse_windows(raw) if os_key == "windows" else parse_unix(raw, os_key)
    return {k: _clean(v) for k, v in list(progs.items())[:MAX_PROGRAMS]}


BROWSER_NAMES = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "brave": "Brave", "vivaldi": "Vivaldi",
                 "chromium": "Chromium", "opera": "Opera", "firefox": "Mozilla Firefox"}
MAX_EXTENSIONS = 2000             # per browser and host


def parse_browser_extensions(raw: str) -> Dict[str, List[Dict[str, Any]]]:
    """details/macos.sh's BPROF / BEXT lines: browser -> [{user, profile, id, version, name}] (an empty list for a
    browser whose data folder exists but holds no extension, so removed ones drop out)."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for line in (raw or "").splitlines():
        c = line.rstrip("\r").split("\t")
        if c[0] == "BPROF" and len(c) >= 2 and c[1] in BROWSER_NAMES:
            out.setdefault(c[1], [])
        elif c[0] == "BEXT" and len(c) >= 6 and c[1] in BROWSER_NAMES and c[4].strip():
            exts = out.setdefault(c[1], [])
            if len(exts) < MAX_EXTENSIONS:
                exts.append({"user": c[2][:128], "profile": c[3][:160], "id": c[4][:200], "version": c[5][:64],
                             "name": (c[6] if len(c) > 6 else "").strip()[:200]})
    return out


def store(host, os_key: str, raw: str, via: str, now: Optional[datetime] = None) -> int:
    """Parse and keep the read on the host; returns how many programs it covers. The caller commits.
    On a Mac the read also lists the browsers' extensions: kept where the Windows / Linux browser read keeps them
    (software_facts.<browser>.properties.extensions), which Shadow AI and the AI register read."""
    programs = parse(os_key, raw)
    host.software_details_json = {"read_at": (now or datetime.now(timezone.utc)).isoformat(), "via": via,
                                  "os": os_key, "programs": programs}
    if (os_key or "").lower() == "darwin":
        from grc.services.software_track import store_host_facts
        for browser, exts in parse_browser_extensions(raw).items():
            store_host_facts(host, browser, {"product": BROWSER_NAMES[browser],
                                             "properties": {"extensions": {"status": "discovered", "data": exts}}},
                             now.replace(tzinfo=None) if now else None, via=via)
    return len(programs)


def _strip(name: str) -> str:
    return re.sub(r"\s*\(.*?\)|\s+v?\d[\d.]*.*$", "", (name or "").lower()).strip()


def details_for(host, name: Optional[str]) -> Optional[Dict[str, Any]]:
    """The in-depth read of one program on this host, or None: by its name, then without version / bitness suffixes."""
    sd = getattr(host, "software_details_json", None)
    progs = (sd or {}).get("programs") if isinstance(sd, dict) else None
    if not isinstance(progs, dict) or not name:
        return None
    key = name.strip().lower()
    hit = progs.get(key)
    if hit is None:
        want = _strip(key)
        hit = next((v for k, v in progs.items() if want and _strip(k) == want), None)
    return {**hit, "read_at": sd.get("read_at"), "via": sd.get("via")} if hit else None


def summary(d: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The few facts a register row shows: signer, running, ports, services, folders and configs read."""
    if not d:
        return None
    files = d.get("files") or []
    signed = next((f for f in files if str(f.get("signature", "")).lower() == "valid"), None)
    signer = (signed or {}).get("signer") or ""
    m = re.search(r"(?:^|,\s*)CN=([^,]+)", signer)
    has_sig = any("signature" in f for f in files)          # Linux packages carry no signature on the file
    return {"signed": bool(signed) if has_sig else None, "signer": (m.group(1) if m else signer)[:80] or None,
            "running": len(d.get("running") or []), "ports": (d.get("ports") or [])[:6],
            "services": len(d.get("services") or []), "autostart": len(d.get("autostart") or []) + len(d.get("tasks") or []),
            "folders": len(d.get("folders") or []), "configs": sum(len(f.get("configs") or []) for f in d.get("folders") or []),
            "file_types": len(d.get("file_types") or []), "via": d.get("via")}


def ai_facts(host, software_key: Optional[str]) -> Optional[Dict[str, Any]]:
    """What AI Discovery found for this program on this host (models, MCP servers, listening, approval), or None."""
    try:
        from grc.modules.ai_inventory.service import ai_item_for   # AI Discovery session's helper (may not be deployed yet)
    except ImportError:
        return None
    try:
        it = ai_item_for(host, software_key) if software_key else None
    except Exception:  # noqa: BLE001 - an AI lookup never breaks a software page
        return None
    if not it:
        return None
    keep = ("row_id", "key", "category", "name", "version", "running", "listen", "models", "mcp_servers", "users",
            "risk", "approval", "last_seen")
    return {k: it.get(k) for k in keep if it.get(k) not in (None, "", [], {})}


def profile_deep(host, name: Optional[str], software_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The in-depth read (and AI facts) for a software page: {read_at, via, install{}, files[], running[], ports[],
    services[], autostart[], tasks[], file_types[], folders[], ai{}}; None when neither was read."""
    d = details_for(host, name)
    ai = ai_facts(host, software_key)
    if not d and not ai:
        return None
    d = d or {}
    when = str(d.get("install_date") or "")
    when = f"{when[:4]}-{when[4:6]}-{when[6:8]}" if re.fullmatch(r"\d{8}", when) else (when or None)   # Windows writes 20261110
    install = {"Installed on": when, "Scope": d.get("scope"), "Architecture": d.get("architecture"),
               "Install folder": d.get("install_location"), "Size": f"{int(d['size_kb']) // 1024} MB" if str(d.get("size_kb") or "").isdigit() and int(d["size_kb"]) >= 1024 else (f"{d['size_kb']} KB" if d.get("size_kb") else None),
               "Installer": d.get("installer"), "Bundle id": d.get("bundle_id"), "Support link": d.get("url") or d.get("help"),
               "Update link": d.get("update_url")}
    out = {"read_at": d.get("read_at"), "via": d.get("via"), "install": {k: v for k, v in install.items() if v},
           "icon": icon_src(d),
           "publisher": d.get("publisher"), "version": d.get("version"), "uninstall": d.get("uninstall"),
           **{k: d.get(k) for k in ("files", "running", "ports", "services", "autostart", "tasks", "file_types", "folders", "components")}}
    if ai:
        out["ai"] = ai
    return out


_DETAILS_DIR = __import__("pathlib").Path(__file__).resolve().parents[3] / "agent" / "details"
_FILE = {"windows": "windows.ps1", "linux": "linux.sh", "darwin": "macos.sh"}


def script(os_key: str) -> str:
    """The same file the agent embeds (agent/details/*), for the credentialed scan."""
    return (_DETAILS_DIR / _FILE[os_key]).read_text(encoding="utf-8")


def read_agentless(run, host, os_key: str) -> int:
    """The credentialed scan's in-depth read: run(script) -> stdout over the scan's own login (WinRM stdin or SSH)."""
    if os_key == "windows":
        body = "[Console]::OutputEncoding=[Text.Encoding]::UTF8\n$budget=70\n" + script("windows")
    else:
        body = script(os_key)
    out = run(body)
    if not (out or "").strip():
        return 0
    return store(host, os_key, out, "credentialed_scan")
