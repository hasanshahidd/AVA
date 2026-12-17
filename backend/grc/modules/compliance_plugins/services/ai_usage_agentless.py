"""Agentless AI usage: on every scan / rescan, list the AI programs' session files on the host (SSH or WinRM, read-only,
with the scan's own login), read what is new since the last scan and store it exactly as the agent's push is stored
(ai_observability.local_usage). The read position per file is kept on the server (the host keeps nothing).

Bounded per scan (bytes and time); what is left is read by the next rescan, oldest-unread last. A file that shrank was
rewritten: it is read again from the start (storage is idempotent)."""
from __future__ import annotations

import base64
import json
import re
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

READ_CHUNK = 1 << 20              # bytes per file per read
BIG_LINE = 8 << 20                # one line may be this long (pictures, big tool output); longer lines are skipped
SCAN_BYTES = 160 << 20            # read per scan
SCAN_SECONDS = 240
PUSH_BYTES = 4 << 20              # sliced lines stored per push
MAX_LIST = 20000
_WIN_CMD_BUDGET = 2200            # the WinRM command-line budget (ai_agentless._WIN_BATCH_MAX less margin)


# ─── listing ─────────────────────────────────────────────────────────────────

def _q_sh(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def _q_ps(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _since_local(spec: Dict[str, Any]) -> str:
    """find -newermt reads the host's local time: a day earlier covers every time zone (re-reading is harmless)."""
    from datetime import timedelta
    t = datetime.strptime(spec["since"][:19], "%Y-%m-%dT%H:%M:%S") - timedelta(days=1)
    return t.strftime("%Y-%m-%d %H:%M:%S")


def _octal(s: str) -> str:
    """s as printf %b octal escapes: a path in a command can then never look like a denied word (rm, dd, New-x)."""
    return "".join(f"\\0{b:03o}" for b in s.encode("utf-8"))


_UNIX = ("linux", "darwin")


_SAFE_WILD = re.compile(r"^[A-Za-z0-9._*?-]+$")


def _globs(spec: Dict[str, Any], oses) -> List[List[str]]:
    """Every program's globs (home-relative, as segments), each once."""
    out: List[List[str]] = []
    for s in spec["sources"]:
        for o in oses:
            for g in s["globs"][o]:
                segs = (g[2:] if g.startswith("~/") else g).split("/")
                for x in [segs] + ([segs[:-1] + [segs[-1] + "-wal"]] if s.get("kind") == "sqlite" else []):
                    if x not in out:
                        out.append(x)
    return out


def _wild(seg: str) -> bool:
    return any(c in seg for c in "*?[")


def _sh_glob(segs: List[str]) -> str:
    """A shell pathname pattern under "$h": literal folders quoted, wildcard ones bare (our own constants only)."""
    parts = []
    for seg in segs:
        if not _wild(seg):
            parts.append(_q_sh(seg))
        elif _SAFE_WILD.match(seg):
            parts.append(seg)
        else:
            raise ValueError(f"unsafe glob segment {seg!r}")
    return "\"$h\"/" + "/".join(parts)


def linux_list_script(spec: Dict[str, Any]) -> str:
    """Each glob is expanded by the shell, folder by folder (only the folders a pattern names are listed); a "**"
    glob is searched with find under its fixed folder. GNU find prints size/time; macOS find has no -printf (stat -f)."""
    since = _q_sh(_since_local(spec))
    body = []
    for segs in _globs(spec, _UNIX):
        if "**" in segs:
            i = next(n for n, x in enumerate(segs) if _wild(x))
            body.append("d=" + _sh_glob(segs[:i]) + "; [ -d \"$d\" ] && L \"$d\" -name " + _q_sh(segs[-1]) + ";")
        else:
            body.append("set -- " + _sh_glob(segs) + "; [ -e \"$1\" ] && L \"$@\" -maxdepth 0;")
    return ("if find / -maxdepth 0 -printf '' 2>/dev/null ; then G=1; else G=0; fi; "
            "L() { if [ $G = 1 ]; then find \"$@\" -type f -newermt " + since + " -printf '%s\\t%T@\\t%p\\n' 2>/dev/null ; "
            "else find \"$@\" -type f -newermt " + since + " -exec stat -f '%z %m %N' {} + 2>/dev/null ; fi; }; "
            "{ echo /root; echo /var/root; for d in /home/* /Users/*; do echo \"$d\"; "
            "[ -d \"$d\" ] && ! ls -A \"$d\" 2>/dev/null | grep -q '^[.]' && for e in \"$d\"/*; do echo \"$e\"; done; done; "
            "{ getent passwd 2>/dev/null || cat /etc/passwd ; } | awk -F: '$3>=1000 && $3<65534 {print $6}'; } | sort -u | "
            "while IFS= read -r h; do [ -d \"$h\" ] || continue; case \"$h\" in /|/nonexistent|/var/empty) continue;; esac; "
            "printf '#H\\t%s\\n' \"$h\"; " + " ".join(body) + " done | head -n " + str(MAX_LIST) + "\n")


def win_list_script(spec: Dict[str, Any]) -> str:
    """Each glob is followed folder by folder (a wildcard folder: only the matching sub-folders); a junction or link
    (attribute 1024) is never followed, so no one's folder leads into another's. "**": every folder below."""
    globs = "".join("$GL+=,@(" + ",".join(_q_ps(x) for x in segs) + ");" for segs in _globs(spec, ("windows",)))
    since = spec["since"][:19]
    return ("$ErrorActionPreference='SilentlyContinue';$o=@();$GL=@();" + globs + "$t=[datetime]" + _q_ps(since) + ";"
            "$HS=@([IO.Directory]::GetDirectories($env:SystemDrive+'\\Users'));"
            "foreach($k in (Get-ChildItem 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\ProfileList')){"
            "$pp=[Environment]::ExpandEnvironmentVariables([string]$k.GetValue('ProfileImagePath'));"
            "if($pp -and -not $pp.StartsWith($env:SystemRoot,'OrdinalIgnoreCase') -and [IO.Directory]::Exists($pp)){$HS+=$pp}};"
            "$HS=@($HS|Sort-Object -Unique);"
            "foreach($h in $HS){if([IO.File]::GetAttributes($h) -band 1024){continue};$o+=('#H'+\"`t\"+$h);"
            "foreach($g in $GL){$cur=@('\\\\?\\'+$h);$last=$g.Count-1;for($i=0;$i -lt $last -and $cur.Count;$i++){$seg=$g[$i];$nx=@();"
            "foreach($c in $cur){if($seg -eq '**'){$w=[Collections.Stack]::new();$w.Push($c);while($w.Count){$y=$w.Pop();$nx+=$y;"
            "foreach($s in [IO.Directory]::GetDirectories($y)){if(-not ([IO.File]::GetAttributes($s) -band 1024)){$w.Push($s)}}}}"
            "else{foreach($s in [IO.Directory]::GetDirectories($c,$seg)){if(-not ([IO.File]::GetAttributes($s) -band 1024)){$nx+=$s}}}};$cur=$nx};"
            "foreach($c in $cur){foreach($f in [IO.Directory]::GetFiles($c,$g[$last])){$i2=[IO.FileInfo]::new($f);"
            "if(-not ($i2.Attributes -band 1024) -and $i2.LastWriteTimeUtc -gt $t){$o+=($i2.Length.ToString()+\"`t\"+[int64]($i2.LastWriteTimeUtc-[datetime]'1970-01-01')"
            ".TotalSeconds+\"`t\"+$f)}}}}};$o[0.." + str(MAX_LIST - 1) + "] -join \"`n\"")


def parse_listing(text: str, spec: Dict[str, Any], windows: bool) -> List[Dict[str, Any]]:
    """[{key, user, path, size, mtime}] for the files a source's globs name, newest first."""
    from grc.modules.ai_observability.local_usage import match
    out, home = [], None
    for line in (text or "").splitlines():
        line = line.rstrip("\r")
        if line.startswith("#H\t"):
            home = line[3:].replace("\\", "/").rstrip("/")
            continue
        parts = line.split("\t", 2) if "\t" in line else line.split(None, 2)     # GNU find (tabs) | macOS stat (spaces)
        if len(parts) != 3 or not parts[0].isdigit():
            continue
        path = parts[2][4:] if parts[2].startswith("\\\\?\\") else parts[2]
        norm = path.replace("\\", "/")
        segs = norm.split("/")
        if home and (norm.lower() if windows else norm).startswith((home.lower() if windows else home) + "/"):
            user, rel = home.rsplit("/", 1)[-1] or "root", norm[len(home) + 1:]
        elif windows:      # C:/Users/<user>/...
            if len(segs) < 4:
                continue
            user, rel = segs[2], "/".join(segs[3:])
        elif norm.startswith("/root/") or norm.startswith("/var/root/"):
            user, rel = "root", norm.split("/root/", 1)[1]
        elif (norm.startswith("/home/") or norm.startswith("/Users/")) and len(segs) > 3:
            user, rel = segs[2], "/".join(segs[3:])
        else:
            continue
        oses = ("windows",) if windows else _UNIX
        wal = rel.endswith("-wal")
        want = rel[:-4] if wal else rel
        if windows:      # Windows folder names ignore case: AppData\roaming is AppData\Roaming
            want = want.lower()
        src = next((s for s in spec["sources"] if (not wal or s.get("kind") == "sqlite")
                    and any(match(want, [g.lower() for g in s["globs"][o]] if windows else s["globs"][o])
                            for o in oses)), None)
        if src is None:
            continue
        key = src["key"]
        try:
            mtime = float(parts[1])
        except ValueError:
            mtime = 0.0
        out.append({"key": key, "user": user, "path": path, "size": int(parts[0]), "mtime": mtime, "wal": wal})
    wals = {f["path"][:-4]: f for f in out if f["wal"]}
    files = [f for f in out if not f["wal"]]
    for f in files:                               # a database's -wal goes with it (its recent writes are there)
        w = wals.get(f["path"])
        f["wal_size"], f["wal_mtime"] = (w["size"], w["mtime"]) if w else (0, 0.0)
    return sorted(files, key=lambda f: -max(f["mtime"], f["wal_mtime"]))


# ─── reading ─────────────────────────────────────────────────────────────────

def linux_read_script(reqs: List[Tuple[str, int, int]]) -> str:
    # base64 | tr: GNU and macOS alike (macOS base64 has no -w)
    return "\n".join(f"echo '@@'; f=$(printf '%b' '{_octal(p)}'); tail -c +{off + 1} \"$f\" 2>/dev/null | head -c {n} "
                     f"| base64 | tr -d '\\n'; echo" for p, off, n in reqs) + "\n"


def win_read_script(reqs: List[Tuple[str, int, int]]) -> str:
    # paths as hex: no folder name can match the WinRM filter's Verb-Noun / alias words
    # "$L+=,@(...)": a one-file batch stays a list of one (PowerShell would flatten @(@(a,b,c)) into three values)
    items = "".join(f"$L+=,@('{(chr(92) * 2 + '?' + chr(92) + p).encode('utf-8').hex()}',{off},{n});" for p, off, n in reqs)
    return ("$ErrorActionPreference='SilentlyContinue';$r=@();$L=@();" + items + "foreach($q in $L){$s='';$h=$q[0];"
            "$pb=[byte[]]::new($h.Length/2);for($i=0;$i -lt $pb.Length;$i++){$pb[$i]=[Convert]::ToByte($h.Substring(2*$i,2),16)};"
            "$fs=[IO.File]::Open([Text.Encoding]::UTF8.GetString($pb),'Open','Read','ReadWrite,Delete');if($fs){$null=$fs.Seek($q[1],0);"
            "$b=[byte[]]::new($q[2]);$n=$fs.Read($b,0,$q[2]);$fs.Close();$s=[Convert]::ToBase64String($b,0,$n)};"
            "$r+=('@@'+$s)};$r -join \"`n\"")


def _win_groups(reqs: List[Tuple[str, int, int]]) -> List[List[Tuple[str, int, int]]]:
    groups, cur, size = [], [], 0
    for r in reqs:
        n = 2 * len(r[0].encode("utf-8")) + 50     # hex path + offsets
        if cur and size + n > _WIN_CMD_BUDGET - 400:
            groups.append(cur)
            cur, size = [], 0
        cur.append(r)
        size += n
    return groups + ([cur] if cur else [])


def parse_reads(text: str) -> List[bytes]:
    out = []
    for part in (text or "").split("@@")[1:]:
        try:
            out.append(base64.b64decode(part.strip() or b""))
        except (ValueError, TypeError):
            out.append(b"")
    return out


def complete_lines(chunk: bytes) -> Tuple[List[bytes], int]:
    """The whole lines in chunk and the bytes they take (a trailing partial line is read again next time)."""
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], 0
    # "\n" only, as the agent (bytes.splitlines would also cut at a lone "\r" in a text line)
    return [x.rstrip(b"\r") for x in chunk[:end].split(b"\n")], end + 1


# ─── transport ───────────────────────────────────────────────────────────────

class _Remote:
    def __init__(self, creds: Dict[str, Any], transport: str):
        self.windows = transport == "windows"
        self.creds, self.session = creds, None

    def run(self, script: str, timeout: int = 120) -> str:
        if self.windows:
            from grc.modules.compliance_plugins.runners.winrm_runner import _is_command_safe
            safe, reason = _is_command_safe(script)
            if not safe:
                raise RuntimeError(reason)
            if self.session is None:
                import winrm  # type: ignore
                c = self.creds
                if not c.get("winrm_endpoint") or not c.get("winrm_username") or not c.get("winrm_password"):
                    raise RuntimeError("WinRM credentials missing (endpoint/username/password)")
                self.session = winrm.Session(
                    c["winrm_endpoint"], auth=(c["winrm_username"], c["winrm_password"]),
                    transport=(c.get("winrm_transport") or "ntlm").lower(),
                    server_cert_validation=(c.get("winrm_server_cert_validation") or "validate").lower(),
                    ca_trust_path=c.get("winrm_ca_trust_path"), read_timeout_sec=timeout + 10, operation_timeout_sec=timeout)
            # stdin, not run_ps: the listing script is longer than the ~8 KB Windows command line
            from grc.services.agentless_apps import run_ps_stdin
            return run_ps_stdin(self.session, script, timeout=timeout)
        from grc.modules.compliance_plugins.services.ai_agentless import _ssh_exec
        return _ssh_exec(self.creds, script, timeout)

    def read(self, reqs: List[Tuple[str, int, int]]) -> List[bytes]:
        if not self.windows:
            return parse_reads(self.run(linux_read_script(reqs)))
        out: List[bytes] = []
        for g in _win_groups(reqs):
            got = parse_reads(self.run(win_read_script(g)))
            out += got + [b""] * (len(g) - len(got))
        return out


# ─── one scan ────────────────────────────────────────────────────────────────

def _positions(db: Session, tenant_id: int, host, keys) -> Dict[str, Dict[str, int]]:
    import hashlib
    from grc.modules.ai_observability.models import AiObsSource
    out = {}
    for k in keys:
        fp = hashlib.sha256(f"local|{host.id}|{k}".encode()).hexdigest()
        src = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint == fp).first()
        out[k] = dict(src.sync_state or {}) if src is not None and isinstance(src.sync_state, dict) else {}
    from grc.modules.ai_observability.local_usage import reread_keys
    for k in reread_keys(db, tenant_id, host.id):      # read with older rules: read again (stored lines are not doubled)
        if k in out:
            out[k] = {}
    return out


def _save_positions(db: Session, tenant_id: int, host, pos: Dict[str, Dict[str, int]]) -> None:
    import hashlib
    from grc.modules.ai_observability.models import AiObsSource
    for k, p in pos.items():
        fp = hashlib.sha256(f"local|{host.id}|{k}".encode()).hexdigest()
        src = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint == fp).first()
        if src is not None:
            src.sync_state = dict(p)
    db.commit()


def _progress(files: List[Dict[str, Any]], pos: Dict[str, Dict[str, Any]],
              wish_at: Optional[datetime] = None) -> Dict[str, Dict[str, int]]:
    """Read progress per program; with wish_at also the asked-for days (range / range_left). shortcut: as the agent,
    a file changed since wish_at counts whole in range."""
    out: Dict[str, Dict[str, int]] = {}
    for f in files:
        d = out.setdefault(f["key"], {"total": 0, "done": 0, "files": 0, "ahead": 0})
        d["ahead"] += max(0, f["size"] - int(pos.get(f["key"], {}).get(f["path"], 0) or 0))
        if wish_at is not None:
            d.setdefault("range", 0)
            d.setdefault("range_left", 0)
            changed = datetime.fromtimestamp(max(f["mtime"], f.get("wal_mtime") or 0), timezone.utc).replace(tzinfo=None)
            if changed >= wish_at:
                d["range"] += f["size"]
                d["range_left"] += max(0, f["size"] - int(pos.get(f["key"], {}).get(f["path"], 0) or 0))
                g = pos.get(f["key"], {}).get("g|" + f["path"])
                if g and (_when(g[2]) is None or _when(g[2]) >= wish_at):
                    d["range_left"] += g[1] - g[0]
        d["total"] += f["size"]
        g = pos.get(f["key"], {}).get("g|" + f["path"])
        d["done"] += max(0, min(int(pos.get(f["key"], {}).get(f["path"], 0) or 0), f["size"]) - (g[1] - g[0] if g else 0))
        d["files"] += 1
    return out


RECENT_MIN = 1 << 20              # less unread than this: a file is read in order
PROBE = 64 << 10                  # bytes read at each step of the search for the recent part
GAP_CHUNK = 4 << 20               # the skipped older part is read back in time in pieces of this size
MAX_PASSES = 30                   # scans back to back while one stopped at SCAN_BYTES (more is waiting)


def _objs(lines: List[bytes], s: Dict[str, Any], spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Session lines as the reader wants them (markdown text, or the kept and slimmed JSON objects)."""
    from grc.modules.ai_observability import local_usage as LU
    out = []
    for raw in lines:
        if s["kind"] == "markdown":
            out.append({"text": LU.cut_utf8(raw.decode("utf-8", "replace").rstrip("\r"), spec["string_cap"])})
            continue
        try:
            o = json.loads(raw.decode("utf-8", "replace"))     # invalid bytes replaced, as the agent's Go does
        except ValueError:
            continue
        if isinstance(o, dict) and LU.kept(o, s):
            out.append(LU.slim(o, s, spec["string_cap"]))
    return out


def _when(v: Optional[str]) -> Optional[datetime]:
    """An RFC 3339 time as naive UTC, or None."""
    from datetime import timezone
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


def _line_time(raw: bytes, field: str) -> Optional[str]:
    try:
        o = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None
    v = o.get(field) if isinstance(o, dict) else None
    return v if isinstance(v, str) and _when(v) else None


def _probe_time(chunk: bytes, skip_first: bool, field: str) -> Tuple[int, Optional[datetime]]:
    """Where the first whole line in chunk starts, and the first time on a line from there (None: none found)."""
    start = chunk.find(b"\n") + 1 if skip_first else 0
    if skip_first and start == 0:
        return len(chunk), None
    lines, _ = complete_lines(chunk[start:])
    return start, next((_when(t) for t in (_line_time(r, field) for r in lines[:50]) if t), None)


def _written_before(f: Dict[str, Any], cutoff: datetime) -> bool:
    m = f.get("mtime") or 0.0
    return m > 0 and datetime.fromtimestamp(m, timezone.utc).replace(tzinfo=None) < cutoff


def _jump_to_recent(remote: "_Remote", files: List[Dict[str, Any]], by_key: Dict[str, Any],
                    pos: Dict[str, Dict[str, Any]], recent: Optional[str]) -> None:
    """Recent first: a file whose unread part starts before `recent` continues from its first line at or after it (a
    binary search on byte offsets, all files at once); the skipped part is kept as "g|<file>": [from, to, time]."""
    cutoff = _when(recent)
    if cutoff is None:
        return
    span: Dict[str, List[int]] = {}
    field: Dict[str, str] = {}
    for f in files:
        s, p = by_key[f["key"]], f["path"]
        off = int(pos[f["key"]].get(p, 0) or 0)
        if s.get("recent_field") and not s.get("header") and s["kind"] == "jsonl" and off < f["size"] \
                and not pos[f["key"]].get("g|" + p) and _written_before(f, cutoff):
            # not written since the recent window began: all of its unread part is older history (no probing)
            pos[f["key"]][p] = f["size"]
            pos[f["key"]]["g|" + p] = [off, f["size"], None]
            continue
        if s.get("recent_field") and not s.get("header") and s["kind"] == "jsonl" and f["size"] - off >= RECENT_MIN \
                and not pos[f["key"]].get("g|" + p):
            span[p], field[p] = [off, f["size"], off], s["recent_field"]
    if not span:
        return
    first = dict(zip(span, remote.read([(p, span[p][0], PROBE) for p in span])))
    for p in list(span):                            # already recent where it stands (or no times): read in order
        t = _probe_time(first[p], False, field[p])[1]
        if t is None or t >= cutoff:
            del span[p]
    while True:
        active = [p for p, (lo, hi, _f) in span.items() if hi - lo > PROBE]
        if not active:
            break
        mids = {p: span[p][0] + (span[p][1] - span[p][0]) // 2 for p in active}
        for p, chunk in zip(active, remote.read([(p, mids[p], PROBE) for p in active])):
            t = _probe_time(chunk, True, field[p])[1]
            span[p][0 if t is not None and t < cutoff else 1] = mids[p]
    if not span:
        return
    exact = remote.read([(p, lo, 2 * PROBE + (hi - lo)) for p, (lo, hi, _f) in span.items()])
    for (p, (lo, _hi, frm)), chunk in zip(span.items(), exact):
        skip = chunk.find(b"\n") + 1 if lo > frm else 0
        if lo > frm and not skip:
            continue
        at = lo + skip
        for raw in chunk[skip:].split(b"\n")[:-1]:  # byte-exact: the offset counts every line's own length
            t = _when(_line_time(raw, field[p]))
            if t is not None and t >= cutoff:
                break
            at += len(raw) + 1
        f = next(x for x in files if x["path"] == p)
        if at - frm < RECENT_MIN or at > f["size"]:   # at == size: nothing recent, all of it is older history
            continue
        pos[f["key"]][p] = at
        pos[f["key"]]["g|" + p] = [frm, at, None]


def collect_usage(db: Session, host, creds: Dict[str, Any], transport: str) -> Dict[str, Any]:
    """Read and store the host's new AI session lines. Returns counts. Raises on a transport failure."""
    from grc.modules.ai_observability import local_usage as LU
    if transport == "wmi":                          # WMI has no shell
        return {"skipped": transport}
    tid = host.tenant_id
    spec = LU.agent_spec(db, tid)
    by_key = {s["key"]: s for s in spec["sources"]}
    remote = _Remote(creds, transport)
    db.commit()                                     # the connection goes back to the pool while the host answers
    listing = remote.run(win_list_script(spec) if remote.windows else linux_list_script(spec))
    files = parse_listing(listing, spec, remote.windows)
    pos = _positions(db, tid, host, by_key)
    live = {f["path"] for f in files}
    for k in pos:                                   # files that are gone (or past retention) are forgotten
        pos[k] = {p: o for p, o in pos[k].items() if _file_of(p) in live}
    for f in files:
        if _kind(by_key, f) in LINE_KINDS and pos[f["key"]].get(f["path"], 0) > f["size"]:
            pos[f["key"]][f["path"]] = 0            # rewritten
            pos[f["key"]]["l|" + f["path"]] = 0
            pos[f["key"]]["g|" + f["path"]] = None
    started, read_total, stored = time.monotonic(), 0, {"lines": 0, "pushes": 0}
    wish = LU.wanted_since(db, tid, host.id)        # older days a user asked for (None: the last day only)
    wish_at = _when(wish) if wish else None
    pending: List[Dict[str, Any]] = []
    pending_bytes, pending_pos = 0, []
    sibs: Dict[str, Dict[str, Any]] = {}

    def head(f: Dict[str, Any], line: int) -> List[Dict[str, Any]]:
        """The {"$file": ...} first line a reader asked for: where the chunk starts, the file's time, its side files."""
        s = by_key[f["key"]]
        if not s.get("header"):
            return []
        if f["path"] not in sibs:
            sibs[f["path"]] = _siblings(remote, f["path"], s.get("siblings") or [])
        return [LU.header_line(line, f["mtime"], sibs[f["path"]])]

    def flush() -> None:
        nonlocal pending, pending_bytes, pending_pos
        if not pending and not pending_pos:
            return
        for k, p, o in pending_pos:
            pos[k][p] = o
        LU.store_push(db, tid, host, {"files": pending, "progress": _progress(files, pos, wish_at)}, origin="agentless")
        _save_positions(db, tid, host, pos)
        stored["lines"] += sum(len(x["lines"]) for x in pending)
        stored["pushes"] += 1
        pending, pending_bytes, pending_pos = [], 0, []

    _jump_to_recent(remote, files, by_key, pos, spec.get("recent"))
    todo = [f for f in files if _kind(by_key, f) in LINE_KINDS and pos[f["key"]].get(f["path"], 0) < f["size"]]
    want = {f["path"]: READ_CHUNK for f in todo}
    while todo and read_total < SCAN_BYTES and time.monotonic() - started < SCAN_SECONDS:
        batch = todo[:16]
        reqs = [(f["path"], pos[f["key"]].get(f["path"], 0), want[f["path"]]) for f in batch]
        db.commit()
        chunks = remote.read(reqs)
        nxt = []
        for f, (_p, off, n), chunk in zip(batch, reqs, chunks):
            read_total += len(chunk)
            lines, used = complete_lines(chunk)
            if not used:
                if len(chunk) < n:                  # the file ends in a partial line: wait for the rest
                    continue
                if n < BIG_LINE:                    # one long line: read a bigger piece
                    want[f["path"]] = min(BIG_LINE, n * 4)
                    nxt.append(f)
                    continue
                used = len(chunk)                   # longer than BIG_LINE: skipped (its tail fails to parse)
            objs = _objs(lines, by_key[f["key"]], spec)
            line = int(pos[f["key"]].get("l|" + f["path"], 0) or 0)
            pending.append({"key": f["key"], "user": f["user"], "path": f["path"],
                            "lines": head(f, line) + objs if objs else []})
            pending_pos.extend([(f["key"], f["path"], off + used),
                                (f["key"], "l|" + f["path"], line + chunk[:used].count(b"\n"))])
            pending_bytes += sum(len(r) for r in lines)
            want[f["path"]] = READ_CHUNK
            if off + used < f["size"]:
                nxt.append(f)
            if pending_bytes >= PUSH_BYTES:
                flush()
        todo = nxt + todo[16:]
    # the older parts the jump skipped, newest file first and newest days first: a little each scan, or all the
    # scan has left while a user waits for days not read yet
    for f in files:
        gk = "g|" + f["path"]
        while pos[f["key"]].get(gk) and read_total < SCAN_BYTES and time.monotonic() - started < SCAN_SECONDS:
            frm, to, ct = pos[f["key"]][gk]
            if not (wish_at and (_when(ct) is None or _when(ct) >= wish_at)):
                break                               # older days only while a user asks for them
            at = max(frm, to - GAP_CHUNK)
            db.commit()
            chunk = remote.read([(f["path"], at, to - at)])[0]
            read_total += len(chunk)
            cut = 0
            if at > frm:                            # the line cut at `at` belongs to the next chunk back
                cut = chunk.find(b"\n") + 1 or len(chunk)   # shortcut: one line longer than GAP_CHUNK is skipped
            lines, _used = complete_lines(chunk[cut:])
            field = by_key[f["key"]].get("recent_field") or ""
            ct = next((t for t in (_line_time(r, field) for r in lines[:50]) if t), ct)
            gap = [frm, at + cut, ct] if at + cut > frm else None
            pos[f["key"]][gk] = gap                 # applied now: the loop reads it; saved with the next push
            pending.append({"key": f["key"], "user": f["user"], "path": f["path"],
                            "lines": _objs(lines, by_key[f["key"]], spec)})
            pending_pos.append((f["key"], gk, gap))
            pending_bytes += sum(len(r) for r in lines)
            if pending_bytes >= PUSH_BYTES:
                flush()
    for f in files:                                 # whole files and databases: read again only when they changed
        k = _kind(by_key, f)
        if k in LINE_KINDS or pos[f["key"]].get("m|" + f["path"]) == _marker(f):
            continue
        if read_total >= SCAN_BYTES or time.monotonic() - started >= SCAN_SECONDS:
            break
        s = by_key[f["key"]]
        if f["size"] + f["wal_size"] > (s.get("max_bytes") or AGENTLESS_DB_MAX):
            continue                                # too big to copy over the scan login: the agent reads it
        db.commit()
        data = _whole(remote, f["path"], f["size"])
        if data is None:                            # changed size while being read: next scan
            continue
        read_total += len(data)
        if k == "json":
            objs = LU.whole_lines(data, s, spec["string_cap"])
            if objs is None:
                continue                            # caught mid-write: next scan
            pending.append({"key": f["key"], "user": f["user"], "path": f["path"],
                            "lines": head(f, 0) + objs if objs else []})
            pending_pos.extend([(f["key"], f["path"], f["size"]), (f["key"], "m|" + f["path"], _marker(f))])
        else:
            wal = _whole(remote, f["path"] + "-wal", f["wal_size"]) if f["wal_size"] else b""
            read_total += len(wal or b"")
            rows, cursors = _db_rows(data, wal or b"", s, pos[f["key"]], f["path"])
            if rows is None:
                continue
            pending.append({"key": f["key"], "user": f["user"], "path": f["path"],
                            "lines": [LU.slim(r, s, spec["string_cap"]) for r in rows]})
            done = len(rows) < s["max_rows"] * len(s["queries"])     # more rows than one read: same marker kept
            pending_pos.extend(([(f["key"], f["path"], f["size"]), (f["key"], "m|" + f["path"], _marker(f))] if done else [])
                               + [(f["key"], f"c|{f['path']}|{q}", v) for q, v in cursors.items()])
        flush()
    flush()
    if not stored["pushes"] and files:              # nothing new: still record the progress and the scan time
        LU.store_push(db, tid, host, {"files": [], "progress": _progress(files, pos, wish_at)}, origin="agentless")
    return {"files": len(files), "read_bytes": read_total, **stored,
            "left": sum(max(0, f["size"] - int(pos[f["key"]].get(f["path"], 0) or 0)) for f in files)}


LINE_KINDS = ("jsonl", "markdown")
AGENTLESS_DB_MAX = 64 << 20       # a database (with its -wal) larger than this is left to the agent


def _kind(by_key: Dict[str, Any], f: Dict[str, Any]) -> str:
    return by_key[f["key"]].get("kind", "jsonl")


def _file_of(p: str) -> str:
    """The file a position entry belongs to: "m|<file>" (change marker) and "c|<file>|<query>" (database cursor)."""
    if p.startswith(("m|", "l|", "g|")):
        return p[2:]
    if p.startswith("c|"):
        return p[2:].rsplit("|", 1)[0]
    return p


def _marker(f: Dict[str, Any]) -> str:
    return f"{f['size']}:{int(f['mtime'])}:{f['wal_size']}:{int(f['wal_mtime'])}"


def _siblings(remote: "_Remote", path: str, names: List[str]) -> Dict[str, Any]:
    """The small JSON side files a reader names (workspace.json, thread.json, ...), parsed; missing or big ones left out."""
    from grc.modules.ai_observability import local_usage as LU
    names = [n for n in names if LU.SIBLING_NAME.match(n)]   # never a path elsewhere, even from a tampered spec
    if not names:
        return {}
    paths = [LU.sibling_path(path, n) for n in names]
    out = {}
    for n, data in zip(names, remote.read([(x, 0, LU.SIBLING_MAX + 1) for x in paths])):
        if not data or len(data) > LU.SIBLING_MAX:
            continue
        try:
            doc = json.loads(data.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(doc, (dict, list)):
            out[n] = doc
    return out


def _whole(remote: "_Remote", path: str, size: int) -> Optional[bytes]:
    """The whole file, read in pieces (None when it changed size while being read)."""
    reqs = [(path, off, min(READ_CHUNK, size - off)) for off in range(0, size, READ_CHUNK)]
    out = b""
    for i in range(0, len(reqs), 16):
        out += b"".join(remote.read(reqs[i:i + 16]))
    return out if len(out) == size else None


def _db_rows(data: bytes, wal: bytes, s: Dict[str, Any], pos: Dict[str, Any], path: str):
    """The new rows of a copied database: written to a private temp folder with its -wal, queried, deleted."""
    import os
    import shutil
    import sqlite3
    import tempfile
    from grc.modules.ai_observability import local_usage as LU
    d = tempfile.mkdtemp(prefix="ai-usage-")
    try:
        f = os.path.join(d, "db.sqlite")
        with open(f, "wb") as fh:
            fh.write(data)
        if wal:
            with open(f + "-wal", "wb") as fh:
                fh.write(wal)
        cursors = {str(q): pos[f"c|{path}|{q}"] for q in range(len(s["queries"])) if f"c|{path}|{q}" in pos}
        try:
            return LU.sqlite_rows(f, s, cursors)
        except sqlite3.Error:
            return None, {}                         # copied mid-write: next scan
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ─── background run (after a collect) ───────────────────────────────────────

_RUNNING: set = set()
_LOCK = __import__("threading").Lock()
MAX_PARALLEL = 4                  # hosts read at once: a bulk rescan must not use up the database connection pool
_SLOTS = __import__("threading").BoundedSemaphore(MAX_PARALLEL)
AGENT_FRESH_MINUTES = 90          # a host whose agent reported this recently is read by the agent, not here
ASSET_WAIT_SECONDS = 120          # a host first created by this collect exists once the collect commits


def _agent_reads(db: Session, tenant_id: int, host_id: int) -> bool:
    from datetime import timedelta
    try:
        from grc.models import ComplianceAgent
    except ImportError:
        return False
    since = datetime.utcnow() - timedelta(minutes=AGENT_FRESH_MINUTES)
    return db.query(ComplianceAgent.id).filter(ComplianceAgent.tenant_id == tenant_id, ComplianceAgent.asset_id == host_id,
                                               ComplianceAgent.last_heartbeat_at >= since).first() is not None


def run_for_host(bind, tenant_id: int, host_id: int, creds: Dict[str, Any], transport: str) -> Optional[Dict[str, Any]]:
    from sqlalchemy.orm import Session as _S
    from grc.models import ITAsset
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    with _LOCK:
        if host_id in _RUNNING:
            return None
        _RUNNING.add(host_id)
    _SLOTS.acquire()
    db = _S(bind=bind)
    try:
        host, waited = None, 0
        while host is None and waited <= ASSET_WAIT_SECONDS:
            host = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id == host_id).first()
            if host is None:
                time.sleep(5)
                waited += 5
                db.rollback()
        if host is None or not ai_discovery_enabled(db, tenant_id) or _agent_reads(db, tenant_id, host_id):
            return None
        for _ in range(MAX_PASSES):                 # again at once while a scan stopped at its byte budget
            out = collect_usage(db, host, creds, transport)
            logger.info("AI usage (agentless) for host %s: %s", host_id, out)
            if (out.get("read_bytes") or 0) < SCAN_BYTES:
                break
        return out
    except Exception as e:  # noqa: BLE001 - the next rescan continues from the last stored position
        db.rollback()
        logger.warning("AI usage (agentless) failed for host %s", host_id, exc_info=True)
        from grc.modules.ai_observability.local_usage import note_read_error
        note_read_error(db, tenant_id, host_id, f"could not read the PC ({type(e).__name__}); it is tried again at its next scan")
        return None
    finally:
        db.close()
        _SLOTS.release()
        with _LOCK:
            _RUNNING.discard(host_id)


def start_in_background(bind, tenant_id: int, host_id: int, creds: Dict[str, Any], transport: str) -> None:
    from grc.services import agentless_jobs
    if transport == "wmi":
        return
    agentless_jobs.submit("ai_usage", host_id, run_for_host, bind, tenant_id, host_id, creds, transport)


def read_now(db: Session, tenant_id: int, host_id: int) -> bool:
    """Read one host's AI history now (a user asked for days not read yet), with its saved scan login. False when no
    saved login covers it (the next scan reads it). Never raises: the page that asked must still load."""
    try:
        from grc.models import ITAsset
        from grc.modules.asset_discovery.services.deep_collect import (
            _credentials_dict, agent_managed, credential_for_asset)
        host = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id == host_id).first()
        if host is None or not host.ip_address or agent_managed(host):    # its agent sends its own chats
            return False
        fam = (host.os_family or "").lower()       # as the asset rescan picks it
        transport = "linux" if fam.startswith(("linux", "ubuntu", "debian", "rhel", "centos", "fedora", "darwin", "mac")) \
            else "windows"
        prof = credential_for_asset(db, host, transport)
        if prof is None:
            return False
        start_in_background(db.get_bind(), tenant_id, host_id, _credentials_dict(prof, host.ip_address, transport),
                            transport)
        return True
    except Exception:  # noqa: BLE001
        logger.info("AI usage (agentless): read now not started for host %s", host_id, exc_info=True)
        return False
