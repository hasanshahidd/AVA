"""Agentless AI provider keys: per scan / rescan, over the scan's own WinRM or SSH login, read-only. The same rules
the agent embeds (agent/ai_keys_rules.json, read by agent/ai_keys.go), turned here into one PowerShell or POSIX sh
script that finds the keys AND fingerprints them on the PC: only provider, fp (first 32 hex of SHA-256), the last 4
characters and where it was found come back. Stored like the agent's push (grc.modules.ai_keys.store_sightings)."""
from __future__ import annotations

import json
import logging
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from grc.modules.compliance_plugins.services.ai_usage_agentless import _q_ps, _q_sh
from grc.modules.ai_keys.service import MAX_ITEMS, MAX_WHERE, _secretish

logger = logging.getLogger(__name__)

SCRIPT_SECONDS = 240                # the sweep's time (below) plus the env and fixed-file reads
# PowerShell / sh walk and read about 3x slower than the agent's Go (measured: a 26,000-folder home in 41 s vs 15 s):
# the same reach as the agent's sweep needs 3x its time. Every other rule and cap is the agent's.
SWEEP_SLOWER = 3
RULES_FILE = Path(__file__).resolve().parents[5] / "agent" / "ai_keys_rules.json"
_SKIP_HOMES = ("public", "default", "default user", "all users", "shared", "defaultapppool", "guest")


@lru_cache(maxsize=1)
def rules() -> Dict[str, Any]:
    r = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    r.pop("_doc", None)
    return r


def _files(os_key: str) -> List[Dict[str, str]]:
    r = rules()
    return r["files"]["all"] + r["files"][os_key]


def _prefix_re(posix: bool) -> str:
    """Where a reported key can start: a token run beginning with a provider's fixed prefix (sk-, AIza, ...). A text
    with no such place and no named match holds no key: the slow per-token matching is skipped (most files)."""
    import re
    heads = [re.match(r"\^([A-Za-z0-9_-]*)", rx).group(1) for _name, rx in rules()["providers"]]
    if not all(heads):        # a provider with no fixed prefix: every token run may be a key
        return rules()["token"]
    alts = "|".join(sorted(set(heads)))     # [A-Za-z0-9_-] only: nothing to escape (grep -E warns on "\-")
    return ("(^|[^A-Za-z0-9_-])(" if posix else "(?<![A-Za-z0-9_-])(?:") + alts + ")"


def _union() -> str:
    return "|".join("(" + p[1] + ")" for p in rules()["providers"])


# ─── Windows (PowerShell 5.1, run through stdin: the script is longer than WinRM's command line) ──────────────────

_WIN_BODY = r"""
$sha=[Security.Cryptography.SHA256]::Create()
$TOK=[regex]$R.token
$NR=[regex]::new($R.named_re,'IgnoreCase')
$TAIL=[regex]'[A-Za-z0-9_-]+$'
$PV=@(); foreach($p in $R.providers){ $PV+=,@($p[0],[regex]$p[1]) }
$o=[Collections.Generic.List[string]]::new()
function IsPh($k){ $l=$k.ToLowerInvariant(); foreach($w in $R.placeholder_words){ if($l.Contains($w)){ return $true } }
  $d=[Collections.Generic.HashSet[char]]::new(); foreach($c in $k.ToCharArray()){ if(($c -cmatch '[A-Za-z0-9]')){ [void]$d.Add($c) } }
  return ($d.Count -lt $R.min_distinct) }
function ProvOf($t){ foreach($p in $PV){ if($p[1].IsMatch($t)){ if($p[0] -eq '' -or (IsPh $t)){ return '-' }; return $p[0] } }; return '' }
function Emit($p,$k,$kind,$where,$scope,$user,$app){
  $h=($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($k))|ForEach-Object{ $_.ToString('x2') }) -join ''
  $o.Add("K`t$p`t$($h.Substring(0,32))`t$($k.Substring($k.Length-4))`t$kind`t$where`t$scope`t$user`t$app") }
function Scan($text,$kind,$where,$scope,$user,$app){ if(-not ($PRE.IsMatch($text) -or $NR.IsMatch($text))){ return }
  foreach($m in $NR.Matches($text)){ $v=$m.Value; $n=$v.Substring(0,$v.IndexOfAny([char[]]"`"' `t=:")).ToUpperInvariant()
    $k=$TAIL.Match($v).Value; if((ProvOf $k) -ne '' -or (IsPh $k)){ continue }; Emit $R.named.$n $k $kind $where $scope $user $app }
  foreach($m in $TOK.Matches($text)){ $p=ProvOf $m.Value; if($p -ne '' -and $p -ne '-'){ Emit $p $m.Value $kind $where $scope $user $app } } }
"""

_WIN_REAL_ENV = r"""
function RegEnv($path,$scope,$user){ $k=Get-Item -LiteralPath $path; if(-not $k){ return }
  foreach($n in $k.GetValueNames()){ $kd=[string]$k.GetValueKind($n)
    if($kd -eq 'String' -or $kd -eq 'ExpandString'){ Scan ($n+'='+$k.GetValue($n,$null,'DoNotExpandEnvironmentNames')) 'env' $n $scope $user '' } } }
RegEnv 'Registry::HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Session Manager\Environment' 'machine' ''
foreach($s in @(Get-ChildItem 'Registry::HKEY_USERS' | ForEach-Object{ $_.PSChildName })){
  $pp=(Get-ItemProperty -LiteralPath ('Registry::HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\'+$s)).ProfileImagePath
  if(-not $pp){ continue }; $pp=[Environment]::ExpandEnvironmentVariables($pp)
  if($env:SystemRoot -and $pp.StartsWith($env:SystemRoot,'OrdinalIgnoreCase')){ continue }
  RegEnv ('Registry::HKEY_USERS\'+$s+'\Environment') 'user' (Split-Path $pp -Leaf) }
"""

_WIN_REAL_HOMES = r"""
$sd=$env:SystemDrive; if(-not $sd){ $sd='C:' }
$HS=@([IO.Directory]::GetDirectories($sd+'\Users'))
foreach($k in (Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList')){
  $pp=[Environment]::ExpandEnvironmentVariables([string]$k.GetValue('ProfileImagePath'))
  if($pp -and -not ($env:SystemRoot -and $pp.StartsWith($env:SystemRoot,'OrdinalIgnoreCase')) -and [IO.Directory]::Exists($pp)){ $HS+=$pp } }
$seen=@{}; $HL=@()
foreach($h in $HS){ $u=Split-Path $h -Leaf; $nk=$h.Replace('\','/').TrimEnd('/').ToLowerInvariant()
  if($seen[$nk] -or ($SKIP -contains $u.ToLowerInvariant()) -or $u.StartsWith('.')){ continue }; $seen[$nk]=1; $HL+=,@($u,$h) }
"""

_WIN_FILES = r"""
foreach($h in $HL){ foreach($f in $FL){ $p=[IO.Path]::Combine($h[1],$f[0].Replace('/','\'))
  if(-not [IO.File]::Exists($p)){ continue }
  try { $fs=[IO.File]::Open($p,'Open','Read','ReadWrite'); try { $b=[IO.BinaryReader]::new($fs).ReadBytes($R.max_bytes) } finally { $fs.Dispose() } } catch { continue }
  $t=[Text.Encoding]::UTF8.GetString($b); if($t -eq ''){ continue }
  if($f[2]){ $t=(([regex]$f[2]).Matches($t) | ForEach-Object{ $_.Value }) -join "`n" }
  Scan $t 'file' ('~/'+$f[0]) 'user' $h[0] $f[1] } }
"""

# The agent's keys sweep (agent/ai_keys_sweep.go keysSweep), same rules ("sweep"), same order and caps: every root
# ($SR: (folder, user); user '' = a drive root, machine scope) gets an equal share of the files and time left;
# config files are read while walking, code files after every walk. shortcut: in a folder its files come before its
# subfolders (the agent: one name order), which only matters past the file or time cap. Junctions / symlinks are never entered or read,
# cloud-only (OneDrive Files On-Demand) files and folders are left alone, a root inside another is walked as itself.
_WIN_REAL_SWEEP_ROOTS = r"""
$SR=@(); foreach($h in $HL){ $SR+=,@($h[1],$h[0]) }
foreach($d in [IO.DriveInfo]::GetDrives()){ if([string]$d.DriveType -eq 'Fixed'){ $SR+=,@($d.RootDirectory.FullName,'') } }
"""

# PowerShell names ignore case: never $r here, it would be the rules $R
_WIN_SWEEP = r"""
$SW=$R.sweep; $SKD=@{}; foreach($n in $SW.skip_dirs){ $SKD[$n]=1 }; $SKR=@{}; foreach($n in $SW.skip_root_dirs){ $SKR[$n]=1 }
$ISR=@{}; foreach($s in $SR){ $ISR[$s[0].Replace('\','/').ToLowerInvariant().TrimEnd('/')]=1 }
$SKF=@{}; foreach($h in $HL){ foreach($f in $FL){ $SKF[[IO.Path]::Combine($h[1],$f[0].Replace('/','\')).Replace('\','/').ToLowerInvariant()]=1 } }
$CLOUD=0x1000 -bor 0x40000 -bor 0x400000; $ORD=[Collections.IComparer][StringComparer]::Ordinal
$ctr=@{n=0}; $code=[Collections.Generic.List[object]]::new(); $clk=[Diagnostics.Stopwatch]::StartNew(); $budget=1000*[double]$SWS
function ReadKeys($p,$who){ $ctr.n++
  try { $fs=[IO.File]::Open($p,'Open','Read','ReadWrite'); try { $b=[IO.BinaryReader]::new($fs).ReadBytes($R.max_bytes) } finally { $fs.Dispose() } } catch { return }
  $t=[Text.Encoding]::UTF8.GetString($b); if($t -ne ''){ Scan $t 'file' $p $who[0] $who[1] '' } }
# checked when read: a cloud-only file, a link, an over-size file or a fixed-list file is not read and not counted
function Want($p,$who){ try { $e=[IO.FileInfo]::new($p); $a=[int]$e.Attributes
    if(($a -band $CLOUD) -or (($a -band 1024) -and $e.LinkType) -or $e.Length -gt $R.max_bytes -or $SKF.ContainsKey($p.Replace('\','/').ToLowerInvariant())){ return }
    ReadKeys $p $who } catch { } }
function Walk($dir,$depth,$who,$lim,$dl){
  try { $fl=[IO.Directory]::GetFiles($dir); $ds=[IO.DirectoryInfo]::new($dir).GetDirectories() } catch { return $true }
  if($fl.Count){ [Array]::Sort($fl,$ORD); $j=[string]::Join("`n",$fl)
    foreach($m in $RXF.Matches($j)){ if($ctr.n -ge $lim -or $clk.ElapsedMilliseconds -ge $dl){ return $false }; Want $m.Value $who }
    if($code.Count -lt $SWF){ foreach($m in $RXC.Matches($j)){ if($code.Count -ge $SWF){ break }; $code.Add(@($m.Value,$who)) } } }
  if($ds.Count -gt 1){ $ks=[string[]]$ds.Name; [Array]::Sort([Array]$ks,[Array]$ds,$ORD) }
  foreach($e in $ds){ try {
    if($ctr.n -ge $lim -or $clk.ElapsedMilliseconds -ge $dl){ return $false }
    $a=[int]$e.Attributes; $nm=$e.Name.ToLowerInvariant()
    if(($a -band $CLOUD) -or (($a -band 1024) -and $e.LinkType) -or $depth -ge $SWD -or $SKD.ContainsKey($nm) -or ($depth -eq 1 -and $SKR.ContainsKey($nm)) -or $ISR.ContainsKey($e.FullName.Replace('\','/').ToLowerInvariant())){ continue }
    if(-not (Walk $e.FullName ($depth+1) $who $lim $dl)){ return $false } } catch { continue } }
  return $true }
for($i=0; $i -lt $SR.Count; $i++){ $left=$SR.Count-$i; $now=$clk.ElapsedMilliseconds
  if($ctr.n -ge $SWF -or $now -ge $budget){ break }
  $lim=$ctr.n+[Math]::Floor(($SWF-$ctr.n+$left-1)/$left); $dl=$now+($budget-$now)/$left
  $who=@('machine',''); if($SR[$i][1]){ $who=@('user',$SR[$i][1]) }
  [void](Walk $SR[$i][0] 1 $who $lim $dl) }
foreach($q in $code){ if($ctr.n -ge $SWF -or $clk.ElapsedMilliseconds -ge $budget){ break }; Want $q[0] $q[1] }
"""


def _ps_rows(var: str, rows: Sequence[Sequence[str]]) -> str:
    return "$" + var + "=@();" + "".join("$" + var + "+=,@(" + ",".join(_q_ps(x) for x in r) + ");" for r in rows) + "\n"


Sweep = Tuple[Sequence[Tuple[str, str]], int, int, int]   # ([(folder, user '' = machine)], max files, depth, seconds)


def _glob_re(globs: Sequence[str]) -> str:
    """The file-name globs as one .NET regex over a folder's newline-joined full paths: a match is a wanted file's full
    path (the name after the last backslash fits a glob). No '>' in it: the read-only filter reads that as a write."""
    import re
    alts = ["".join("[^\\\\\\n]*" if c == "*" else "[^\\\\\\n]" if c == "?" else re.escape(c) for c in g) for g in globs]
    return "(?m)^[^\\n]*\\\\(?:" + "|".join(alts) + ")$"


def _sweep_caps(sweep: Optional[Sweep]) -> Tuple[int, int, int]:
    s = rules()["sweep"]
    return ((int(s["max_files"]), int(s["max_depth"]), int(s["max_seconds"]) * SWEEP_SLOWER) if sweep is None
            else tuple(sweep[1:]))


def win_script(homes: Optional[Sequence[Tuple[str, str]]] = None,
               env: Optional[Sequence[Tuple[str, str, str, str]]] = None, sweep: Optional[Sweep] = None) -> str:
    """homes [(user, folder)] / env [(scope, user, name, value)] / sweep replace the PC's own (tests only). With homes
    given and no sweep, nothing is swept."""
    head = ("$ErrorActionPreference='SilentlyContinue'\n[Console]::OutputEncoding=[Text.Encoding]::UTF8\n"
            "$R=(@'\n" + json.dumps(rules()) + "\n'@ | ConvertFrom-Json)\n$PRE=[regex]::new(" + _q_ps(_prefix_re(False)) + ")\n"
            "$SKIP=@(" + ",".join(_q_ps(s) for s in _SKIP_HOMES) + ")\n"
            + _ps_rows("FL", [(f["path"], f["app"], f.get("only", "")) for f in _files("windows")]))
    if env is None:
        env_part = _WIN_REAL_ENV
    else:
        env_part = _ps_rows("EV", env) + "foreach($e in $EV){ Scan ($e[2]+'='+$e[3]) 'env' $e[2] $e[0] $e[1] '' }\n"
    homes_part = _WIN_REAL_HOMES if homes is None else _ps_rows("HL", homes)
    sweep_part = ""
    if homes is None or sweep is not None:
        files, depth, seconds = _sweep_caps(sweep)
        sweep_part = ((_WIN_REAL_SWEEP_ROOTS if sweep is None else _ps_rows("SR", sweep[0]))
                      + f"$SWF={files}; $SWD={depth}; $SWS={seconds}\n"
                      + "$RXF=[regex]::new(" + _q_ps(_glob_re(rules()["sweep"]["files"])) + ",'IgnoreCase')\n"
                      + "$RXC=[regex]::new(" + _q_ps(_glob_re(rules()["sweep"]["code_files"])) + ",'IgnoreCase')\n"
                      + _WIN_SWEEP)
    return head + _WIN_BODY + env_part + homes_part + _WIN_FILES + sweep_part + "$o -join \"`n\"\n"


# ─── Linux / macOS (POSIX sh: grep -E, sed -E, sha256sum or shasum) ─────────────────────────────────────────────

_SH_BODY = r"""
if command -v sha256sum >/dev/null 2>&1 ; then H() { printf '%s' "$1" | sha256sum | cut -c1-32; }
else H() { printf '%s' "$1" | shasum -a 256 | cut -c1-32; }; fi
P() { printf '%s\n' "$1" | grep -qiE "$PW" && return 0
  [ "$(printf '%s' "$1" | fold -w1 | grep '[A-Za-z0-9]' | sort -u | wc -l | tr -d ' ')" -lt "$MD" ]; }
O() { printf 'K\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$(H "$2")" "$(printf '%s' "$2" | tail -c 4)" "$3" "$4" "$5" "$6" "$7"; }
S() { x=$1; shift
  printf '%s\n' "$x" | grep -aoiE "$NRE" | while IFS= read -r m; do
    k=$(printf '%s\n' "$m" | grep -oE '[A-Za-z0-9_-]+$'); n=$(printf '%s\n' "$m" | grep -oE '^[A-Za-z_]+' | tr a-z A-Z)
    printf '%s\n' "$k" | grep -qE "$UN" && continue; P "$k" && continue; O "$(N "$n")" "$k" "$@"; done
  printf '%s\n' "$x" | grep -aoE "$TK" | grep -E "$UN" | while IFS= read -r k; do
    p=$(C "$k"); [ -n "$p" ] && [ "$p" != - ] || continue; P "$k" && continue; O "$p" "$k" "$@"; done; }
F() { f="$HD/$1"; [ -f "$f" ] || return 0; t=$(head -c "$MB" "$f"); [ -n "$t" ] || return 0
  [ -n "$3" ] && t=$(printf '%s\n' "$t" | grep -aoE -- "$3"); S "$t" file "~/$1" user "$HU" "$2"; }
E() { head -c "$MB" "$1" 2>/dev/null | grep -E "$2" | sed -E "$3" | while IFS= read -r l; do S "$l" env "${l%%=*}" "$4" "$5" ""; done; }
"""

_SH_REAL_HOMES = r"""HL() { { echo /root; echo /var/root; for d in /home/* /Users/*; do echo "$d"; [ -d "$d" ] && ! ls -A "$d" 2>/dev/null | grep -q '^[.]' && for e in "$d"/*; do echo "$e"; done; done; { getent passwd 2>/dev/null || cat /etc/passwd ; } | awk -F: '$3>=1000 && $3<65534 {print $6}'; } | sort -u | while IFS= read -r h; do [ -d "$h" ] || continue; case "$h" in /|/nonexistent|/var/empty) continue;; esac; u=$(basename "$h"); case "$(printf '%s' "$u" | tr A-Z a-z)" in """ + "|".join(
    '"' + s + '"' for s in _SKIP_HOMES) + r"""|.*) continue;; esac; printf '%s\t%s\n' "$u" "$h"; done | head -n 500; }
"""

_SH_ENV_RE = "^[[:blank:]]*(export[[:blank:]]+)?[A-Za-z_][A-Za-z0-9_]*="
_SH_RC_RE = "^[[:blank:]]*export[[:blank:]]+[A-Za-z_][A-Za-z0-9_]*="


# The keys sweep in sh (see _WIN_SWEEP): SR lists "folder<TAB>user" (user '' = machine scope). find never follows a
# link and -type f is never a link; files are listed in byte order and only the ones holding a key-like match are read.
# NX drops what lies in another root inside this one (walked as itself). shortcut: a capped walk takes files in
# sorted-path order, not folder-by-folder like the agent, and the fixed files are skipped under every root (the agent:
# under homes only); both only matter past the file cap or for a machine root, which Linux / macOS do not have.
_SH_SWEEP = r"""
TB="$(printf '\t')"; SEND=$(( $(date +%s) + SWS )); SWN=0; SWC=''
RK() { printf '%s\n' "$1" | grep . | cut -f1 | tr '\n' '\000' | xargs -0 grep -laiE -e "$NRE" -e "$PRE" 2>/dev/null | while IFS= read -r f; do
  [ "$(date +%s)" -lt "$SEND" ] || break
  u=$(printf '%s\n' "$1" | awk -F "$TB" -v p="$f" '$1 == p { print $2; exit }'); sc=user; [ -n "$u" ] || sc=machine
  S "$(head -c "$MB" "$f")" file "$f" "$sc" "$u" ""; done; }
NX() { awk -v c="$1" 'BEGIN { n = split(ENVIRON["SRL"], a, "\n"); for (i = 1; i <= n; i++) { split(a[i], b, "\t"); if (index(b[1], c "/") == 1) R[++m] = b[1] } } { for (i = 1; i <= m; i++) if (index($0, R[i] "/") == 1) next; print }'; }
SRL=$(SR); export SRL; NRT=$(printf '%s\n' "$SRL" | grep -c .); I=0
while IFS="$TB" read -r SD SU; do
  [ -n "$SD" ] || continue; LEFT=$((NRT - I)); I=$((I + 1))
  if [ "$SWN" -ge "$SWF" ] || [ "$(date +%s)" -ge "$SEND" ]; then break; fi
  L=$(LC "$SD" | head -n $(( (SWF - SWN + LEFT - 1) / LEFT )) | while IFS= read -r f; do printf '%s\t%s\n' "$f" "$SU"; done)
  [ -n "$L" ] && SWN=$((SWN + $(printf '%s\n' "$L" | grep -c .)))
  RK "$L"
  SWC="$SWC
$(LK "$SD" | head -n "$SWF" | while IFS= read -r f; do printf '%s\t%s\n' "$f" "$SU"; done)"
done <<EOF
$SRL
EOF
if [ $((SWF - SWN)) -gt 0 ]; then RK "$(printf '%s\n' "$SWC" | grep . | head -n $((SWF - SWN)))"; fi
"""


def _sh_sweep(sweep: Optional[Sweep]) -> str:
    r, s = rules(), rules()["sweep"]
    files, depth, seconds = _sweep_caps(sweep)

    def names(globs: Sequence[str]) -> str:
        return "\\( " + " -o ".join("-iname " + _q_sh(g) for g in globs) + " \\)"
    skip = " -o ".join(["-iname " + _q_sh(d) for d in s["skip_dirs"]]
                       + ["-ipath \"$1\"/" + _q_sh(d) for d in s["skip_root_dirs"]])
    fixed = " -o ".join("-path \"$1\"/" + _q_sh(f["path"]) for k in ("all", "linux", "darwin") for f in r["files"][k])
    # -size -Nk = at most N-1 KiB (find rounds up): max_bytes is a whole number of KiB
    walk = ("find \"$1\" -mindepth 1 -maxdepth " + str(depth) + " \\( -type d \\( " + skip + " \\) -prune \\) -o \\( "
            "-type f -size -" + str(int(r["max_bytes"]) // 1024 + 1) + "k {names} ! \\( " + fixed
            + " \\) -print \\) 2>/dev/null | sort | NX \"$1\"; }\n")
    roots = ("SR() { HL | while IFS=\"$(printf '\\t')\" read -r u d; do printf '%s\\t%s\\n' \"$d\" \"$u\"; done; }\n"
             if sweep is None else
             "SR() { " + " ".join("printf '%s\\t%s\\n' " + _q_sh(d) + " " + _q_sh(u) + ";" for d, u in sweep[0]) + " :; }\n")
    return (roots + f"SWF={files}; SWD={depth}; SWS={seconds}\n"
            + "LC() { " + walk.replace("{names}", names(s["files"])) + "LK() { " + walk.replace("{names}", names(s["code_files"]))
            + _SH_SWEEP)


def unix_script(homes: Optional[Sequence[Tuple[str, str]]] = None, etc: Optional[str] = None,
                os_key: Optional[str] = None, sweep: Optional[Sweep] = None) -> str:
    """homes [(user, folder)], etc (the /etc/environment path), os_key (linux / darwin) and sweep replace the PC's own
    (tests only). With homes given and no sweep, nothing is swept."""
    r = rules()
    provs = list(r["providers"])
    classify = "C() { " + " el".join(
        "if printf '%s\\n' \"$1\" | grep -qE " + _q_sh(rx) + "; then echo " + (name or "-") + ";"
        for name, rx in provs) + " fi; }\n"
    named = "N() { case \"$1\" in " + " ".join(k + ") echo " + v + ";;" for k, v in r["named"].items()) + " esac; }\n"

    def calls(os_name: str) -> str:
        return " ".join("F " + _q_sh(f["path"]) + " " + _q_sh(f["app"]) + " " + _q_sh(f.get("only", "")) + ";"
                        for f in _files(os_name))
    rc = " ".join("E \"$HD/" + n + "\" " + _q_sh(_SH_RC_RE) + " " + _q_sh("s/^[[:blank:]]*export[[:blank:]]+//")
                  + " user \"$HU\";" for n in r["unix_env"]["user"])
    os_test = ("[ \"$(uname -s)\" = Darwin ]" if os_key is None else ("true" if os_key == "darwin" else "false"))
    homes_part = _SH_REAL_HOMES if homes is None else (
        "HL() { " + " ".join("printf '%s\\t%s\\n' " + _q_sh(u) + " " + _q_sh(d) + ";" for u, d in homes) + " :; }\n")
    return ("export LC_ALL=C\nTK=" + _q_sh(r["token"]) + "; UN=" + _q_sh(_union()) + "; NRE=" + _q_sh(r["named_re"])
            + "; PRE=" + _q_sh(_prefix_re(True)) + "; PW=" + _q_sh("|".join(r["placeholder_words"])) + "; MD=" + str(int(r["min_distinct"]))
            + "; MB=" + str(int(r["max_bytes"])) + "\n" + classify + named + _SH_BODY + homes_part
            + "E " + _q_sh(etc or r["unix_env"]["machine"]) + " " + _q_sh(_SH_ENV_RE) + " "
            + _q_sh("s/^[[:blank:]]*(export[[:blank:]]+)?//") + " machine \"\"\n"
            + "if " + os_test + "; then D=1; else D=0; fi\n"
            + "HL | while IFS=\"$(printf '\\t')\" read -r HU HD; do " + rc
            + " if [ $D = 1 ]; then " + calls("darwin") + " else " + calls("linux") + " fi; done\n"
            + (_sh_sweep(sweep) if homes is None or sweep is not None else ""))


# ─── the script's output → items (sorted, one per (fp, kind, where): the agent's keysDedupe) ────────────────────

def parse(text: str) -> List[Dict[str, Any]]:
    items = []
    for line in (text or "").splitlines():
        f = line.rstrip("\r").split("\t")
        if len(f) != 9 or f[0] != "K" or len(f[2]) != 32:
            continue
        items.append({"provider": f[1], "fp": f[2], "hint": f[3], "kind": f[4], "where": f[5], "scope": f[6],
                      "user": f[7] or None, "app": f[8] or None})
    items.sort(key=lambda i: (i["kind"], i["where"], i["fp"], i["scope"], i["user"] or ""))
    out, seen = [], set()
    for i in items:
        k = (i["fp"], i["kind"], i["where"])
        if k not in seen and not _refused(i):
            seen.add(k)
            out.append(i)
    return out[:MAX_ITEMS]   # past the server's cap the rest (by kind, place) is left out, as the agent does


def _refused(item: Dict[str, Any]) -> bool:
    """A place the server would refuse (a swept path too long or looking like a key) would refuse every item: left
    out, as the agent's sweep leaves such a file out (keysServerRefuses)."""
    return any(isinstance(v, str) and (len(v) > MAX_WHERE or (len(v) > 4 and _secretish(v)))
               for v in (item["where"], item["user"], item["app"]))


# ─── one scan ────────────────────────────────────────────────────────────────

def _run(creds: Dict[str, Any], transport: str, script: str) -> str:
    if transport != "windows":
        from grc.modules.compliance_plugins.services.ai_agentless import _ssh_exec
        return _ssh_exec(creds, script, SCRIPT_SECONDS)
    from grc.modules.compliance_plugins.runners.winrm_runner import _is_command_safe
    from grc.services.agentless_apps import run_ps_stdin
    import winrm  # type: ignore
    safe, reason = _is_command_safe(script)
    if not safe:
        raise RuntimeError(reason)
    c = creds
    if not c.get("winrm_endpoint") or not c.get("winrm_username") or not c.get("winrm_password"):
        raise RuntimeError("WinRM credentials missing (endpoint/username/password)")
    sess = winrm.Session(c["winrm_endpoint"], auth=(c["winrm_username"], c["winrm_password"]),
                         transport=(c.get("winrm_transport") or "ntlm").lower(),
                         server_cert_validation=(c.get("winrm_server_cert_validation") or "validate").lower(),
                         ca_trust_path=c.get("winrm_ca_trust_path"), read_timeout_sec=SCRIPT_SECONDS + 10,
                         operation_timeout_sec=SCRIPT_SECONDS)
    return run_ps_stdin(sess, script, timeout=SCRIPT_SECONDS)


def collect(db, host, creds: Dict[str, Any], transport: str) -> Dict[str, Any]:
    from datetime import datetime, timezone
    from grc.modules.ai_keys.service import store_sightings
    scanned_at = datetime.now(timezone.utc)
    text = _run(creds, transport, win_script() if transport == "windows" else unix_script())
    return store_sightings(db, host.tenant_id, host.id, parse(text), "agentless", scanned_at=scanned_at)


def run_for_host(bind, tenant_id: int, host_id: int, creds: Dict[str, Any], transport: str) -> Optional[Dict[str, Any]]:
    """Skipped when AI discovery is off or the host's agent reports (its hourly push is the same read)."""
    from sqlalchemy.orm import Session as _S
    from grc.models import ITAsset
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    from grc.modules.compliance_plugins.services.ai_usage_agentless import ASSET_WAIT_SECONDS, _agent_reads
    db = _S(bind=bind, expire_on_commit=False)
    try:
        host, waited = None, 0
        while host is None and waited <= ASSET_WAIT_SECONDS:     # a host first created by this collect: after its commit
            host = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id == host_id).first()
            if host is None:
                time.sleep(5)
                waited += 5
                db.rollback()
        if host is None or not ai_discovery_enabled(db, tenant_id) or _agent_reads(db, tenant_id, host_id):
            return None
        db.commit()   # gives the connection back while the PC is read; the store takes one again
        out = collect(db, host, creds, transport)
        logger.info("AI keys (agentless) for host %s: %s", host_id, out)
        return out
    except Exception:  # noqa: BLE001 - one missed read; the next scan reads again
        db.rollback()
        logger.warning("AI keys (agentless) failed for host %s", host_id, exc_info=True)
        return None
    finally:
        db.close()


def start_in_background(bind, tenant_id: int, host_id: int, creds: Dict[str, Any], transport: str) -> None:
    if transport == "wmi":                                       # no shell over WMI
        return
    from grc.services import agentless_jobs
    agentless_jobs.submit("ai_keys", host_id, run_for_host, bind, tenant_id, host_id, creds, transport)
