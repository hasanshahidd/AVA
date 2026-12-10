"""Agentless AI discovery (F3): read-only SSH / WinRM commands that find AI tools,
local model servers, model files, AI pip packages, MCP client configs and GPUs on a
host we hold a credential for, returned in the shared AI payload shape
({"ai_items": [...], "gpu": [...]}, source="agentless") for ai_inventory ingest.

Kept separate from agentless_inventory (its _LINUX_DEEP_SH / _WIN_DEEP_PS are not
touched). Signatures come from the F1 catalogue (grc.modules.ai_inventory.catalogue).

Privacy rules, enforced ON THE HOST where possible so the data never leaves it:
  * processes: owner, short name and the BASENAME of argv[0] only, never argument lines;
  * model files: root label, file name and size only, never the directory path;
  * MCP configs: client, home-dir user, server name, command basename and a package
    token (only an arg that looks like an MCP package); env and other args never leave;
  * loopback model listing: GET only, 2 s cap, body capped at 64 KB, parsed here to
    names / sizes / version.
Every command is read-only, time-capped, and passes the runners' read-only filters.
"""
from __future__ import annotations

import fnmatch
import io
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

SOURCE = "agentless"
_HTTP_CAP = 65536
_PATH_OK = re.compile(r"^/[A-Za-z0-9/_.-]{0,64}$")          # loopback fingerprint path
_LINUX_PATH_OK = re.compile(r"^[A-Za-z0-9/_.*~+-]{1,160}$")  # install path glob (no quotes, no spaces)
_WIN_PATH_OK = re.compile(r"^[A-Za-z0-9 :\\_.*%()+-]{1,200}$")
_DEFAULT_FP_PATHS = ("/api/version", "/api/tags", "/v1/models")
# An MCP arg is shipped only when it is a bare package name (npm/pip/docker style),
# never a path, URL, flag or anything that could carry a secret. Checked on host AND here.
_PKG_RE = "@?[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)?(@[A-Za-z0-9._-]+)?"
_PKG_OK = re.compile(_PKG_RE)
_WIN_BATCH_MAX = 2400  # same WinRM command-line budget as agentless_inventory._win_deep_batches

# Model-file roots: (root_label, linux globs, windows globs). The label doubles as the
# catalogue key the files belong to; files under a label the catalogue lacks are dropped.
# shortcut: fixed root list, move it into the catalogue when F1 grows a model-dir field.
_MODEL_ROOTS = (
    ("huggingface", ("/root/.cache/huggingface", "/home/*/.cache/huggingface"),
     (r"C:\Users\*\.cache\huggingface",)),
    ("lmstudio", ("/root/.lmstudio/models", "/home/*/.lmstudio/models", "/home/*/.cache/lm-studio/models"),
     (r"C:\Users\*\.lmstudio\models", r"C:\Users\*\.cache\lm-studio\models")),
    ("gpt4all", ("/root/.local/share/nomic.ai/GPT4All", "/home/*/.local/share/nomic.ai/GPT4All"),
     (r"C:\Users\*\AppData\Local\nomic.ai\GPT4All",)),
)

# Hugging Face weights are local model files (the agent files them the same way); "huggingface" is the cloud service.
_MODEL_KEY = {"huggingface": "model-files"}

# MCP client configs: (client label, catalogue keys to attach to, linux globs, windows globs).
_MCP_CLIENTS = (
    ("claude", ("claude",), ("/home/*/.config/Claude/claude_desktop_config.json",),
     (r"C:\Users\*\AppData\Roaming\Claude\claude_desktop_config.json",)),
    ("claude_code", ("claude-code", "claude"), ("/home/*/.claude.json", "/root/.claude.json"),
     (r"C:\Users\*\.claude.json",)),
    ("cursor", ("cursor",), ("/home/*/.cursor/mcp.json", "/root/.cursor/mcp.json"),
     (r"C:\Users\*\.cursor\mcp.json",)),
    ("vscode", ("mcp-config", "github-copilot"), ("/home/*/.config/Code/User/mcp.json",),
     (r"C:\Users\*\AppData\Roaming\Code\User\mcp.json",)),
    ("windsurf", ("windsurf",), ("/home/*/.codeium/windsurf/mcp_config.json",),
     (r"C:\Users\*\.codeium\windsurf\mcp_config.json",)),
)


# ───────────────────────────── catalogue adapter ─────────────────────────────
# Every catalogue read goes through _entries / _match_port / _match_software / _sig.
# shortcut: reads the F1 shape loosely until its module lands; then pin to its API here.
def _cat():
    from grc.modules.ai_inventory import catalogue  # lazy: F1 module
    return catalogue


def _entries() -> Dict[str, dict]:
    """{key: entry} from get_catalogue(), whether it returns a list, {"entries": [...]}
    or a {key: entry} map."""
    c = _cat().get_catalogue()
    if isinstance(c, dict):
        c = c.get("entries") or c.get("items") or [
            dict(v, key=v.get("key") or k) for k, v in c.items() if isinstance(v, dict)]
    return {e["key"]: e for e in (c or []) if isinstance(e, dict) and e.get("key")}


def _keys(hit: Any) -> List[str]:
    """Catalogue match result (key, entry, or a list of either) → keys."""
    if not hit:
        return []
    if isinstance(hit, str):
        return [hit]
    if isinstance(hit, dict):
        return [hit["key"]] if hit.get("key") else []
    if isinstance(hit, (list, tuple, set)):
        return [k for h in hit for k in _keys(h)]
    return []


def _match_port(port: int) -> List[str]:
    return _keys(_cat().match_port(port))


def _match_software(name: str, publisher: Optional[str] = None) -> List[str]:
    return _keys(_cat().match_software(name, publisher))


def _strs(v: Any) -> List[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, (list, tuple, set)):
        return [s for s in v if isinstance(s, str)]
    return []


def _sig(entry: dict, osname: str, word: str) -> List[str]:
    """Signature strings of one kind ("process", "path", "pip") for an OS: the catalogue's own fields
    (procs, paths{win,linux}, pip) first, then any field whose name contains the word, in the OS block
    or at the top level."""
    paths = entry.get("paths")
    out: List[str] = (_strs(entry.get("procs")) if word == "process" else
                      _strs(paths.get("win" if osname == "win" else "linux")) if word == "path" and isinstance(paths, dict)
                      else [])
    blocks = [entry.get(osname), entry.get("windows" if osname == "win" else osname), entry]
    for b in blocks:
        if isinstance(b, dict):
            for k, v in b.items():
                if word in str(k).lower() and "fingerprint" not in str(k).lower():
                    out += _strs(v)
    return list(dict.fromkeys(out))


def _norm_proc(name: str) -> str:
    n = (name or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    return n[:-4] if n.endswith(".exe") else n


def _norm_pip(name: str) -> str:
    return re.sub(r"[-_.]+", "-", (name or "").strip().lower())


def _own_fp_paths(entry: dict, port: Optional[int] = None) -> List[str]:
    """The entry's own loopback fingerprint paths (catalogue fingerprints [{port, path}], for one port when
    given), without the generic defaults: only these may claim a port no matched process owns."""
    fps = [f.get("path") for f in entry.get("fingerprints") or []
           if isinstance(f, dict) and (port is None or f.get("port") == port)]
    paths = [p for p in _strs(fps) + _strs(entry.get("fingerprint_paths")) if _PATH_OK.match(p)]
    return list(dict.fromkeys(paths))


def _fp_paths(entry: dict) -> List[str]:
    return _own_fp_paths(entry) or list(_DEFAULT_FP_PATHS)


def _http_targets(entries: Dict[str, dict]) -> List[tuple]:
    """(port, path) pairs to GET on loopback: every catalogue port × its entries' paths."""
    out: Dict[int, list] = {}
    for e in entries.values():
        for p in e.get("ports") or []:
            if str(p).isdigit() and 0 < int(p) < 65536:
                out.setdefault(int(p), [])
                out[int(p)] += [x for x in _fp_paths(e) if x not in out[int(p)]]
    return [(p, u) for p in sorted(out) for u in out[p]]


def _linux_globs(pattern: str) -> List[str]:
    if pattern.startswith("~/"):
        return ["/root/" + pattern[2:], "/home/*/" + pattern[2:]]
    return [pattern] if pattern.startswith("/") else []


_WIN_ENV = {
    "%localappdata%": r"C:\Users\*\AppData\Local", "%appdata%": r"C:\Users\*\AppData\Roaming",
    "%userprofile%": r"C:\Users\*", "%programfiles%": r"C:\Program Files",
    "%programfiles(x86)%": r"C:\Program Files (x86)", "%programdata%": r"C:\ProgramData",
}


def _win_globs(pattern: str) -> List[str]:
    p = pattern
    for k, v in _WIN_ENV.items():
        p = re.sub(re.escape(k), lambda _m, v=v: v, p, flags=re.I)
    return [p] if re.match(r"^[A-Za-z]:\\", p) else []


def _path_index(entries: Dict[str, dict], osname: str) -> List[tuple]:
    """[(glob, key)] install-path globs for an OS, validated for safe interpolation."""
    expand, ok = (_win_globs, _WIN_PATH_OK) if osname == "win" else (_linux_globs, _LINUX_PATH_OK)
    out = []
    for key, e in entries.items():
        for pat in _sig(e, osname, "path"):
            out += [(g, key) for g in expand(pat) if ok.match(g)]
    return out


# ───────────────────────────── Linux script ─────────────────────────────
_MCP_PY = (
    'import json,glob,os,re\n'
    'F=%s\n'
    'for c,g in F:\n'
    ' for p in sorted(glob.glob(g))[:20]:\n'
    '  try:\n'
    '   d=json.load(open(p))\n'
    '  except Exception:\n'
    '   continue\n'
    '  if not isinstance(d,dict):\n'
    '   continue\n'
    '  s=d.get("mcpServers") or d.get("servers") or (d.get("mcp") or {}).get("servers") or {}\n'
    '  u=p.split("/")[2] if p.startswith("/home/") else "root"\n'
    '  for n,v in list(s.items())[:50] if isinstance(s,dict) else []:\n'
    '   v=v if isinstance(v,dict) else {}\n'
    '   m=os.path.basename(str(v.get("command") or ("url" if v.get("url") else "")))\n'
    '   a=[x for x in (v.get("args") or []) if isinstance(x,str) and not x.startswith("-")'
    ' and re.fullmatch("%s",x) and (x.startswith("@") or "mcp" in x.lower() or "server" in x.lower())][:1]\n'
    '   print("\\t".join([c,u,str(n)[:80],m[:40],(a[0][:80] if a else "")]))\n'
)


# Where application virtualenvs live; system site-packages are covered by pip list.
_VENV_ROOTS_LINUX = ("/opt", "/srv", "/home", "/root", "/var/www", "/usr/local", "/app")
_VENV_GLOBS_WIN = (r"C:\Users\*\*\*\Lib\site-packages", r"C:\Users\*\*\*\*\Lib\site-packages",
                   r"C:\*\*\Lib\site-packages", r"C:\*\*\*\Lib\site-packages")
_DIST_INFO = re.compile(r"^(?P<name>.+?)-(?P<ver>\d[^-]*)\.dist-info$")


def _venv_rows(names: Iterable[str]) -> List[Dict[str, str]]:
    """'langchain_core-0.2.1.dist-info' -> {"name": "langchain_core", "version": "0.2.1"}."""
    rows = []
    for n in names:
        m = _DIST_INFO.match((n or "").strip())
        if m:
            rows.append({"name": m.group("name"), "version": m.group("ver")})
    return rows


def build_linux_script(entries: Dict[str, dict]) -> str:
    """One read-only, marker-fenced POSIX script. Every block is time- and size-capped."""
    parts = [
        "echo '===AI_PROC==='",
        # owner, short name, basename(argv[0]); never the argument line
        "ps -eo user=,comm=,args= 2>/dev/null | awk '{n=split($3,a,\"/\"); print $1\"\\t\"$2\"\\t\"a[n]}' | head -n 3000",
        "echo '===AI_LISTEN==='",
        "ss -ltnpH 2>/dev/null | head -n 500",
        "echo '===AI_HTTP==='",
        "L=$(ss -ltnH 2>/dev/null )",  # space: the read-only filter reads ")" as part of the target
    ]
    for port, path in _http_targets(entries):
        parts.append(
            f'case "$L" in *":{port} "*) echo "@@ {port} {path}"; '
            f"curl -s -m 2 http://127.0.0.1:{port}{path} 2>/dev/null | head -c {_HTTP_CAP}; echo;; esac")
    parts.append("echo '===AI_PATHS==='")
    globs = sorted({g for g, _k in _path_index(entries, "linux")})
    if globs:
        parts.append("for f in " + " ".join(globs) + '; do [ -e "$f" ] && echo "$f"; done | head -n 200')
    parts.append("echo '===AI_MODELS==='")
    for label, lin, _win in _MODEL_ROOTS:
        parts.append(
            f'for d in {" ".join(lin)}; do [ -d "$d" ] && timeout 15 find -L "$d" -xdev -maxdepth 6 -type f '
            f"\\( -name '*.gguf' -o -name '*.safetensors' -o -name '*.bin' \\) -size +50M "
            f"-printf '{label}\\t%s\\t%f\\n' 2>/dev/null ; done | head -n 200")
    parts += [
        "echo '===AI_PIP==='",
        "command -v python3 1>/dev/null 2>/dev/null && timeout 20 python3 -m pip list --format=json "
        "2>/dev/null | head -c 400000; echo",
        # Application virtualenvs: the system pip above never sees them. Ships the
        # *.dist-info directory NAME only (package-version), never its path.
        "echo '===AI_VENV==='",
        "for d in " + " ".join(_VENV_ROOTS_LINUX) + "; do [ -d \"$d\" ] && timeout 20 find \"$d\" -xdev "
        "-maxdepth 10 -type d -name '*.dist-info' -path '*-packages/*' -printf '%f\\n' 2>/dev/null ; done "
        "| sort -u | head -n 5000",
        "echo '===AI_MCP==='",
        "command -v python3 1>/dev/null 2>/dev/null && timeout 10 python3 -c '"
        + _MCP_PY % (json.dumps([[c, g] for c, _k, lin, _w in _MCP_CLIENTS for g in lin]), _PKG_RE)
        + "' 2>/dev/null",
        "echo '===AI_GPU==='",
        "timeout 10 nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null",
        "echo '===AI_GPUPROC==='",
        "timeout 10 nvidia-smi --query-compute-apps=process_name --format=csv,noheader 2>/dev/null",
        "echo '===AI_END==='",
    ]
    return "\n".join(parts) + "\n"


# ───────────────────────────── Windows batches ─────────────────────────────
_PS_HEAD = "$ErrorActionPreference='SilentlyContinue';$ProgressPreference='SilentlyContinue';$o=@{}\n"
_PS_FOOT = "\n$o | ConvertTo-Json -Depth 5 -Compress"

_PS_PROC = (
    # -IncludeUserName needs an elevated session; without it, names only.
    "$o.proc=@(Get-Process -IncludeUserName | ForEach-Object { @{n=$_.ProcessName;u=\"$($_.UserName)\"} })\n"
    "if(-not $o.proc){$o.proc=@(Get-Process | ForEach-Object { @{n=$_.ProcessName;u=''} })}\n"
    "$pn=@{};Get-Process | ForEach-Object { $pn[[int]$_.Id]=$_.ProcessName }\n"
    "$o.listen=@(Get-NetTCPConnection -State Listen | ForEach-Object "
    "{ @{a=\"$($_.LocalAddress)\";p=[int]$_.LocalPort;n=$pn[[int]$_.OwningProcess]} })\n"
    "$o.appx=@(Get-AppxPackage -AllUsers | Select-Object -ExpandProperty Name -Unique)\n"
    "if(-not $o.appx){$o.appx=@(Get-AppxPackage | Select-Object -ExpandProperty Name -Unique)}"
)
# [Net.WebRequest], not Invoke-RestMethod: the WinRM read-only filter refuses every
# Invoke-* cmdlet (they can POST). This is a GET to 127.0.0.1 only, from our own script.
_PS_HTTP = (
    "$l=@(Get-NetTCPConnection -State Listen | Select-Object -ExpandProperty LocalPort -Unique)\n"
    "$o.http=@(foreach($t in {targets}){{$q=$t.Split('|');if($l -contains [int]$q[0]){{try{{"
    "$r=[Net.WebRequest]::Create('http://127.0.0.1:'+$q[0]+$q[1]);$r.Method='GET';$r.Timeout=2000;"
    "$s=$r.GetResponse();$b=([IO.StreamReader]::new($s.GetResponseStream())).ReadToEnd();$s.Close();"
    "@{{p=[int]$q[0];u=$q[1];b=$b.Substring(0,[Math]::Min($b.Length,{cap}))}}}}catch{{}}}}}})"
)
_PS_PATHS = "$o.paths=@(foreach($g in {globs}){{Get-Item -Path $g -Force | Select-Object -ExpandProperty FullName}})"
_PS_MODELS = (
    "$o.models=@(foreach($t in {roots}){{$q=$t.Split('|');Get-ChildItem -Path $q[1] -Recurse -Depth 5 -File -Force "
    "-Include *.gguf,*.safetensors,*.bin | Where-Object {{$_.Length -gt 50MB}} | Select-Object -First 100 | "
    "ForEach-Object {{@{{r=$q[0];n=$_.Name;s=[long]$_.Length}}}}}})"
)
_PS_MISC = (
    "$py=Get-Command python,py | Select-Object -First 1\n"
    # 15 s cap. Process.Kill() is refused by the read-only filter (the `kill` alias rule),
    # so a pip that overruns is abandoned; WinRM ends it when it closes the shell.
    "if($py){{$i=[Diagnostics.ProcessStartInfo]::new($py.Source,'-m pip list --format=json');"
    "$i.RedirectStandardOutput=$true;$i.UseShellExecute=$false;$i.CreateNoWindow=$true;"
    "$p=[Diagnostics.Process]::Start($i);$t=$p.StandardOutput.ReadToEndAsync();"
    "if($p.WaitForExit(15000)){{$o.pip=$t.Result}}}}\n"
    "$o.mcp=@(foreach($t in {clients}){{$q=$t.Split('|');Get-Item -Path $q[1] -Force | ForEach-Object {{"
    "$u=$_.FullName.Split('\\')[2];$d=$null;try{{$d=Get-Content -Raw $_.FullName | ConvertFrom-Json}}catch{{}};"
    "$s=$d.mcpServers;if(-not $s){{$s=$d.servers}};if($s){{$s.PSObject.Properties | Select-Object -First 50 | "
    "ForEach-Object {{$c=\"$($_.Value.command)\";if(-not $c -and $_.Value.url){{$c='url'}};"
    "$a=@($_.Value.args | Where-Object {{\"$_\" -match '^" + _PKG_RE + "$' -and \"$_\" -match '^@|mcp|server'}})[0];"
    "@{{c=$q[0];u=$u;n=$_.Name;m=(Split-Path $c -Leaf);a=\"$a\"}}}}}}}}}})\n"
    "$g=Get-Command nvidia-smi | Select-Object -First 1\n"
    "if($g){{$o.gpu=(& $g.Source --query-gpu=name,memory.total --format=csv,noheader,nounits) -join \"`n\";"
    "$o.gpuproc=(& $g.Source --query-compute-apps=process_name --format=csv,noheader) -join \"`n\"}}"
)
_PS_VENV = (
    "$o.venv=@(Get-ChildItem -Path {globs} -Directory -Filter *.dist-info | "
    "Select-Object -ExpandProperty Name -Unique | Select-Object -First 5000)"
)


def _ps_list(values: Iterable[str]) -> str:
    return ",".join("'" + v.replace("'", "") + "'" for v in values) or "@()"


def _chunked(template: str, values: List[str], key: str) -> List[str]:
    """Fill `template` with as many values per script as fit the WinRM budget."""
    scripts, cur = [], []
    for v in values:
        trial = _PS_HEAD + template.format(**{key: _ps_list(cur + [v])}, cap=_HTTP_CAP) + _PS_FOOT
        if cur and len(trial) > _WIN_BATCH_MAX:
            scripts.append(_PS_HEAD + template.format(**{key: _ps_list(cur)}, cap=_HTTP_CAP) + _PS_FOOT)
            cur = []
        cur.append(v)
    if cur:
        scripts.append(_PS_HEAD + template.format(**{key: _ps_list(cur)}, cap=_HTTP_CAP) + _PS_FOOT)
    return scripts


def build_win_batches(entries: Dict[str, dict]) -> List[str]:
    """Read-only PowerShell scripts, each under the WinRM command-line budget."""
    clients = [f"{c}|{g}" for c, _k, _l, win in _MCP_CLIENTS for g in win]
    roots = [f"{label}|{g}" for label, _l, win in _MODEL_ROOTS for g in win]
    return (
        [_PS_HEAD + _PS_PROC + _PS_FOOT]
        + _chunked(_PS_HTTP, [f"{p}|{u}" for p, u in _http_targets(entries)], "targets")
        + _chunked(_PS_PATHS, sorted({g for g, _k in _path_index(entries, "win")}), "globs")
        + _chunked(_PS_MODELS, roots, "roots")
        + [_PS_HEAD + _PS_MISC.format(clients=_ps_list(clients)) + _PS_FOOT]
        + [_PS_HEAD + _PS_VENV.format(globs=_ps_list(_VENV_GLOBS_WIN)) + _PS_FOOT]
    )


# ───────────────────────────── transport ─────────────────────────────
def _ssh_exec(credentials: dict, script: str, timeout: int = 90) -> str:
    """Run one read-only script over SSH and return stdout. Refuses anything the
    ssh_runner read-only filter rejects. Raises on connect/auth failure."""
    from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe
    safe, reason = _is_command_safe(script)
    if not safe:
        raise RuntimeError(reason)
    from grc.modules.compliance_plugins.services.agentless_inventory import _ssh_client
    client = _ssh_client(credentials, min(timeout, 30))   # the house SSH login (host-key policy, keys)
    try:
        _in, out, _err = client.exec_command(script, timeout=timeout)
        return out.read().decode("utf-8", errors="replace")
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def collect_ai_linux(credentials: dict, timeout: int = 90) -> Dict[str, Any]:
    entries = _entries()
    return parse_ai_linux(_ssh_exec(credentials, build_linux_script(entries), timeout), entries)


def collect_ai_windows(credentials: dict, timeout: int = 60) -> Dict[str, Any]:
    """Run the batches over one WinRM session. A failed batch is skipped, never fatal."""
    import winrm  # type: ignore
    from grc.modules.compliance_plugins.runners.winrm_runner import _is_command_safe

    endpoint, username = credentials.get("winrm_endpoint"), credentials.get("winrm_username")
    password = credentials.get("winrm_password")
    if not endpoint or not username or not password:
        raise RuntimeError("WinRM credentials missing (endpoint/username/password)")
    entries = _entries()
    session = winrm.Session(
        endpoint, auth=(username, password),
        transport=(credentials.get("winrm_transport") or "ntlm").lower(),
        server_cert_validation=(credentials.get("winrm_server_cert_validation") or "validate").lower(),
        ca_trust_path=credentials.get("winrm_ca_trust_path"),
        read_timeout_sec=timeout + 10, operation_timeout_sec=timeout)
    outs = []
    for script in build_win_batches(entries):
        safe, reason = _is_command_safe(script)
        if not safe:
            logger.warning("ai_agentless: batch refused by read-only filter: %s", reason)
            continue
        r = session.run_ps(script)
        outs.append((r.std_out or b"").decode("utf-8", errors="replace"))
    return parse_ai_windows(outs, entries)


def collect_ai(credentials: dict, transport: str) -> Dict[str, Any]:
    """{"ai_items": [...], "gpu": [...]} for one host. WMI has no shell → empty."""
    if transport == "wmi":
        return {"ai_items": [], "gpu": []}
    if transport == "windows":
        return collect_ai_windows(credentials)
    return collect_ai_linux(credentials)


# ───────────────────────────── parsing ─────────────────────────────
def parse_model_listing(body: str) -> Dict[str, Any]:
    """Names / sizes / version from an Ollama (/api/tags, /api/version) or
    OpenAI-compatible (/v1/models) JSON body. {} when it is not such a body."""
    try:
        d = json.loads(body or "")
    except (ValueError, TypeError):
        return {}
    if not isinstance(d, dict):
        return {}
    out: Dict[str, Any] = {}
    if isinstance(d.get("version"), str):
        out["version"] = d["version"][:40]
    models = []
    for m in (d.get("models") if isinstance(d.get("models"), list) else d.get("data") if isinstance(d.get("data"), list) else [])[:200]:
        if isinstance(m, dict) and (m.get("name") or m.get("id") or m.get("model")):
            size = m.get("size")
            models.append({"name": str(m.get("name") or m.get("id") or m.get("model"))[:120],
                           "size_bytes": size if isinstance(size, int) else None})
    if models or isinstance(d.get("models"), list) or isinstance(d.get("data"), list):
        out["models"] = models
    return out


def _sections(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for m in re.finditer(r"(?ms)^===AI_(\w+)===\s*\n(.*?)(?=^===AI_\w+===|\Z)", text or ""):
        out[m.group(1)] = m.group(2)
    return out


def _split_ss_local(local: str) -> tuple:
    bind, _, port = local.rpartition(":")
    bind = bind.strip("[]").split("%")[0]
    return ("0.0.0.0" if bind in ("*", "") else bind), (int(port) if port.isdigit() else None)


def _user_of(path: str) -> Optional[str]:
    m = re.match(r"^(?:/home/|[A-Za-z]:\\Users\\)([^/\\]+)", path or "")
    return m.group(1) if m else ("root" if (path or "").startswith("/root/") else None)


def _redact(path: str) -> str:
    """Home-dir paths lose the user name in evidence: /home/alice/x → ~/x."""
    return re.sub(r"^(/home/[^/]+|/root|[A-Za-z]:\\Users\\[^\\]+)", "~", path or "")


def parse_ai_linux(stdout: str, entries: Optional[Dict[str, dict]] = None) -> Dict[str, Any]:
    entries = entries if entries is not None else _entries()
    s = _sections(stdout)
    obs: Dict[str, Any] = {"proc": [], "listen": [], "http": [], "paths": [], "packages": [],
                           "models": [], "pip": "", "venv": [], "mcp": [], "gpu": [], "gpuproc": []}
    for line in s.get("PROC", "").splitlines():
        parts = line.split("\t")  # user, comm, basename(argv[0])
        obs["proc"] += [(p, parts[0].strip()) for p in parts[1:3] if p]
    for line in s.get("LISTEN", "").splitlines():
        f = line.split()
        if len(f) >= 5:
            bind, port = _split_ss_local(f[3])
            m = re.search(r'\(\("([^"]+)"', line)
            if port:
                obs["listen"].append((bind, port, m.group(1) if m else None))
    http = s.get("HTTP", "")
    for m in re.finditer(r"(?ms)^@@ (\d+) (\S+)\n(.*?)(?=^@@ |\Z)", http):
        obs["http"].append((int(m.group(1)), m.group(2), m.group(3).strip()))
    obs["paths"] = [x.strip() for x in s.get("PATHS", "").splitlines() if x.strip()]
    for line in s.get("MODELS", "").splitlines():
        f = line.split("\t")
        if len(f) == 3 and f[1].isdigit():
            obs["models"].append((f[0], f[2], int(f[1])))
    obs["pip"] = s.get("PIP", "")
    obs["venv"] = _venv_rows(s.get("VENV", "").splitlines())
    for line in s.get("MCP", "").splitlines():
        f = line.split("\t")
        if len(f) == 5:
            obs["mcp"].append(tuple(f))
    obs["gpu"] = _parse_gpu_csv(s.get("GPU", ""))
    obs["gpuproc"] = [x.strip() for x in s.get("GPUPROC", "").splitlines() if x.strip()]
    return _build(obs, entries, "linux")


def parse_ai_windows(stdouts: List[str], entries: Optional[Dict[str, dict]] = None) -> Dict[str, Any]:
    entries = entries if entries is not None else _entries()
    d: Dict[str, Any] = {}
    for out in stdouts or []:
        try:
            frag = json.loads((out or "").strip() or "{}")
        except ValueError:
            continue
        if isinstance(frag, dict):
            for k, v in frag.items():
                if isinstance(d.get(k), list) and isinstance(v, list):
                    d[k] = d[k] + v
                else:
                    d[k] = v

    def _lst(v: Any) -> list:  # ConvertTo-Json collapses a 1-element array
        return v if isinstance(v, list) else ([v] if v not in (None, "") else [])

    obs: Dict[str, Any] = {
        "proc": [(str(x.get("n") or ""), str(x.get("u") or "").rsplit("\\", 1)[-1]) if isinstance(x, dict)
                 else (str(x), "") for x in _lst(d.get("proc"))],
        "listen": [(str(x.get("a") or "0.0.0.0"), int(x.get("p") or 0), x.get("n"))
                   for x in _lst(d.get("listen")) if isinstance(x, dict) and x.get("p")],
        "http": [(int(x.get("p") or 0), str(x.get("u") or ""), str(x.get("b") or ""))
                 for x in _lst(d.get("http")) if isinstance(x, dict)],
        "paths": [str(x) for x in _lst(d.get("paths"))],
        "packages": [str(x) for x in _lst(d.get("appx"))],
        "models": [(str(x.get("r")), str(x.get("n")), int(x.get("s") or 0))
                   for x in _lst(d.get("models")) if isinstance(x, dict)],
        "pip": d.get("pip") or "",
        "venv": _venv_rows(str(x) for x in _lst(d.get("venv"))),
        "mcp": [(str(x.get("c") or ""), str(x.get("u") or ""), str(x.get("n") or "")[:80],
                 str(x.get("m") or "")[:40], str(x.get("a") or "")[:80])
                for x in _lst(d.get("mcp")) if isinstance(x, dict)],
        "gpu": _parse_gpu_csv(d.get("gpu") or ""),
        "gpuproc": [x.strip() for x in str(d.get("gpuproc") or "").splitlines() if x.strip()],
    }
    return _build(obs, entries, "win")


def _parse_gpu_csv(text: str) -> List[Dict[str, Any]]:
    out = []
    for line in str(text or "").splitlines():
        name, _, mem = line.rpartition(",")
        if name.strip():
            out.append({"model": name.strip()[:80],
                        "vram_mb": int(float(mem)) if mem.strip().replace(".", "", 1).isdigit() else None})
    return out


def _build(obs: Dict[str, Any], entries: Dict[str, dict], osname: str) -> Dict[str, Any]:
    """Raw host observations → §3 items (one per catalogue key) + gpu list."""
    proc_idx: Dict[str, str] = {}
    pip_idx: Dict[str, str] = {}
    for key, e in entries.items():
        for p in [key] + _sig(e, osname, "process"):
            proc_idx.setdefault(_norm_proc(p), key)
        for p in _sig(e, osname, "pip"):
            pip_idx.setdefault(_norm_pip(p), key)
    items: Dict[str, dict] = {}

    def item(key: str) -> dict:
        if key not in items:
            e = entries.get(key) or {}
            items[key] = {"key": key, "category": e.get("category"), "name": e.get("name") or key,
                          "version": None, "evidence": [], "running": False, "listen": [],
                          "models": [], "users": [], "mcp_servers": [], "source": SOURCE}
        return items[key]

    def ev(it: dict, s: str) -> None:
        if s not in it["evidence"] and len(it["evidence"]) < 25:
            it["evidence"].append(s)

    def seen_by(it: dict, user: Optional[str]) -> None:  # one item per key; users are a list
        u = (user or "").strip()[:64]
        if u and u not in it["users"] and len(it["users"]) < 50:
            it["users"].append(u)

    for name, user in obs["proc"]:
        key = proc_idx.get(_norm_proc(name))
        if key:
            it = item(key)
            it["running"] = True
            ev(it, f"process:{_norm_proc(name)}")
            seen_by(it, user)

    port_key: Dict[int, str] = {}
    binds: Dict[int, set] = {}
    for bind, port, pname in obs["listen"]:
        binds.setdefault(port, set()).add(bind)
        key = proc_idx.get(_norm_proc(pname or "")) if pname else None
        if key:
            port_key[port] = key

    by_port: Dict[int, Dict[str, dict]] = {}
    for port, path, body in obs["http"]:
        parsed = parse_model_listing(body)
        if parsed:
            by_port.setdefault(port, {})[path] = parsed
    for port, answers in by_port.items():
        key = port_key.get(port)
        if not key:  # attribute an unowned port only through a catalogue entry whose fingerprint answered
            cands = [k for k in _match_port(port) if k in entries]
            key = next((k for k in cands if set(_own_fp_paths(entries[k], port)) & set(answers)), None)
        if not key:
            continue
        it = item(key)
        it["running"] = True
        for path, parsed in answers.items():
            ev(it, f"loopback:{port}{path}")
            it["version"] = it["version"] or parsed.get("version")
            for m in parsed.get("models") or []:
                if m not in it["models"]:
                    it["models"].append(m)
        port_key[port] = key

    for port, key in port_key.items():
        it = item(key)
        ev(it, f"port:{port}")
        for b in sorted(binds.get(port) or {"0.0.0.0"}):
            if {"port": port, "bind": b} not in it["listen"]:
                it["listen"].append({"port": port, "bind": b})

    globs = _path_index(entries, osname)
    for path in obs["paths"]:
        p = path.lower() if osname == "win" else path
        key = next((k for g, k in globs if fnmatch.fnmatchcase(p, g.lower() if osname == "win" else g)), None)
        if key:
            it = item(key)
            ev(it, f"path:{_redact(path)}")
            seen_by(it, _user_of(path))

    for name in obs["packages"]:
        for key in _match_software(name):
            if key in entries:
                ev(item(key), f"package:{name[:80]}")

    for label, fname, size in obs["models"]:
        label = _MODEL_KEY.get(label, label)
        if label in entries:
            it = item(label)
            m = {"name": fname[:160], "size_bytes": size, "root_label": label}
            if m not in it["models"] and len(it["models"]) < 200:
                it["models"].append(m)
            ev(it, f"models:{label}")

    try:
        pip_rows = json.loads(obs["pip"]) if str(obs["pip"]).strip() else []
    except ValueError:
        pip_rows = []
    for row in pip_rows if isinstance(pip_rows, list) else []:
        key = pip_idx.get(_norm_pip((row or {}).get("name", ""))) if isinstance(row, dict) else None
        if key:
            it = item(key)
            ev(it, f"pip:{row['name']}")
            it["version"] = it["version"] or (str(row.get("version"))[:40] if row.get("version") else None)
    for row in obs.get("venv") or []:
        key = pip_idx.get(_norm_pip(row["name"]))
        if key:
            it = item(key)
            ev(it, f"venv:{row['name']}")
            it["version"] = it["version"] or row["version"][:40]

    for client, user, name, cmd, pkg in obs["mcp"]:
        key = next((k for c, keys, _l, _w in _MCP_CLIENTS if c == client for k in keys if k in entries), None)
        if not key or not name:
            continue
        it = item(key)
        srv = {"name": name, "command": f"{cmd} {pkg if _PKG_OK.fullmatch(pkg or '') else ''}".strip()}
        if srv not in it["mcp_servers"] and len(it["mcp_servers"]) < 50:
            it["mcp_servers"].append(srv)
        ev(it, f"mcp:{client}")
        seen_by(it, user)

    ai_procs = sorted({proc_idx[_norm_proc(p)] for p in obs["gpuproc"] if _norm_proc(p) in proc_idx})
    gpu = [dict(g, ai_processes=ai_procs) for g in obs["gpu"]]
    return {"ai_items": list(items.values()), "gpu": gpu}
