# CAIVA software enforcement on an agentless Linux PC (run by the server over SSH as root; software_enforce/agentless.py).
# Same rules and result as the agent (agent/sw_enforce.go): acts only inside the exact install folders / on the exact
# packages this PC's software list recorded; never a system or shared folder, a link, or a security tool. A package
# only finds its running programs (stop); keep stopped acts on own install folders only; a package that runs a system
# service is not acted on in this version (as the agent).
# Input: CAIVA_IN (base64 of lines "kind=<word>" and "name|publisher|loc|pkg|applied|notice=<base64 value>"), set by
# the server on the line before this script. Output: one line "CAIVA_RESULT:<json>".
PATH=/usr/sbin:/usr/bin:/sbin:/bin
MAX_FILES=200
PROTECTED=' msmpeng mssense sensecnc nissrv csfalconservice csfalconcontainer falcond sentinelagent sentinelone cylancesvc cb repmgr xagt taniumclient elastic-agent elastic-endpoint wdavdaemon ava-agent avaagent ava-swagent '
NEVER='/bin/ /sbin/ /usr/sbin/ /lib/ /lib32/ /lib64/ /usr/lib/systemd/ /usr/libexec/ /System/ /boot/ /etc/ /proc/ /sys/ /dev/'
WIDE=' / /usr /usr/local /usr/bin /usr/local/bin /usr/share /usr/lib /usr/local/share /usr/local/lib /opt /applications /home /users /root /mnt /media /srv /var /tmp /library /snap /etc /boot '

KIND=''; NAME=''; PUBLISHER=''; NOTICE=''; LOCS=''; PKGS=''; APPLIED=''; PREFIX=''; VALS=''; EXPECT=''
STATE=failed; DETAIL=''; STOPPED=0; STILL=0; PRIV=false; NOTICED=false
PROGRAMS=''; FILES=''; PROCS=''; OUT_APPLIED=''; VALUES_JSON='[]'; UNINSTALL=''; UNINSTALL_WHY=''; EXIT_CODE=null
BR_ROOT=''   # the file system root (one place, as the agent's brRoot)

js() { printf '%s' "$1" | tr -d '\000-\010\013-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | awk 'BEGIN{ORS=""} NR>1{print "\\n"} {print}'; }
jarr() { # newline list -> JSON array of strings
  printf '%s\n' "$1" | awk 'NF' | { first=1; printf '['
    while IFS= read -r v; do [ "$first" = 1 ] || printf ','; first=0; printf '"%s"' "$(js "$v")"; done; printf ']'; }
}
result() {
  procs=$(printf '%s\n' "$PROCS" | awk 'NF' | { first=1; printf '['
    while IFS= read -r line; do [ "$first" = 1 ] || printf ','; first=0
      printf '{"pid":%s,"path":"%s"}' "${line%% *}" "$(js "${line#* }")"; done; printf ']'; })
  printf 'CAIVA_RESULT:{"state":"%s","detail":"%s","programs":%s,"stopped":%s,"still_running":%s,"privileged":%s,"notice":%s,"files":%s,"processes":%s,"applied":%s,"values":%s,"uninstall":"%s","uninstall_why":"%s","exit_code":%s}\n' \
    "$STATE" "$(js "$DETAIL")" "$(jarr "$PROGRAMS")" "$STOPPED" "$STILL" "$PRIV" "$NOTICED" "$(jarr "$FILES")" "$procs" "$(jarr "$OUT_APPLIED")" "$VALUES_JSON" \
    "$(js "$UNINSTALL")" "$(js "$UNINSTALL_WHY")" "$EXIT_CODE"
  exit 0
}
add() { if [ -z "$1" ]; then printf '%s' "$2"; else printf '%s\n%s' "$1" "$2"; fi; }
names() { printf '%s\n' "$1" | while IFS= read -r p; do [ -n "$p" ] && basename -- "$p"; done | sort -u; }
protected() { b=$(basename -- "$1" | tr 'A-Z' 'a-z'); case "$PROTECTED" in *" ${b%.exe} "*) return 0;; esac; return 1; }
never() { for d in $NEVER; do case "$1" in "$d"*) return 0;; esac; done; return 1; }
inloc() { case "$1" in "${2%/}"/*) return 0;; esac; return 1; }
each() { printf '%s\n' "$1" | awk 'NF'; }   # the lines of a list

locwhy() { # = agent swLocWhy (unix)
  case "$1" in //*) echo 'its recorded install folder is a network or device path'; return;; /*) ;; *) echo 'its recorded install folder is not a full path'; return;; esac
  c="${1%/}"; [ -n "$c" ] || c=/
  low=$(printf '%s' "$c" | tr 'A-Z' 'a-z')
  case "$WIDE" in *" $low "*) echo 'its recorded install folder is a system or shared folder'; return;; esac
  if never "$c/"; then echo 'its recorded install folder is a system or shared folder'; return; fi
  case "$low" in /home/*|/users/*) rest=${low#/*/}; case "$rest" in */*) ;; *) echo 'its recorded install folder is a system or shared folder'; return;; esac;; esac
  if [ -L "$c" ] || [ "$(readlink -f -- "$c" 2>/dev/null)" != "$c" ]; then echo 'its recorded install folder is a link'; return; fi
}
mine() { # a file inside one of the item's own (allowed) recorded folders, by its real path (no "..", no link above it)
  [ "$(readlink -f -- "$1" 2>/dev/null)" = "$1" ] || return 1
  while IFS= read -r l; do [ -n "$l" ] && [ -z "$(locwhy "$l")" ] && inloc "$1" "$l" && return 0; done <<EOF
$LOCS
EOF
  return 1
}
pkg_installed() {
  [ "$(dpkg-query -W -f='${db:Status-Status}' "$1" 2>/dev/null)" = installed ] && return 0
  rpm -q "$1" >/dev/null 2>&1
}
pkg_programs() { # = agent swPackageFiles: the package's runnable files; refuses a package that runs a system service
  out=$(dpkg -L "$1" 2>/dev/null); [ -n "$(printf '%s' "$out" | tr -d '[:space:]')" ] || out=$(rpm -ql "$1" 2>/dev/null)
  if printf '%s\n' "$out" | grep -Eq '/systemd/system/|^/etc/init\.d/'; then echo 'SERVICE'; return; fi
  printf '%s\n' "$out" | grep '^/' | while IFS= read -r f; do [ -f "$f" ] && [ ! -L "$f" ] && [ -x "$f" ] && printf '%s\n' "$f"; done
}
running() { # "pid path" of processes whose program is in a recorded folder or is a recorded package's program
  for d in /proc/[0-9]*; do pid=${d#/proc/}
    [ "$pid" -gt 4 ] && [ "$pid" != "$$" ] || continue
    exe=$(readlink "$d/exe" 2>/dev/null) || continue; exe=${exe% (deleted)}
    [ -n "$exe" ] || continue; never "$exe" && continue; protected "$exe" && continue
    if mine "$exe" || printf '%s\n' "$PKGFILES" | grep -qxF -- "$exe"; then printf '%s %s\n' "$pid" "$exe"; fi
  done
}
stop_pids() { # = agent posixBlocker.stop: TERM, up to 5 s, then KILL; prints how many are still alive
  for p in $1; do kill -TERM "$p" 2>/dev/null; done
  i=0; alive=$1; while [ $i -lt 10 ] && [ -n "$(printf '%s' "$alive" | tr -d ' ')" ]; do sleep 0.5; i=$((i+1))
    next=''; for p in $alive; do kill -0 "$p" 2>/dev/null && next="$next $p"; done; alive=$next; done
  for p in $alive; do kill -KILL "$p" 2>/dev/null; done
  sleep 0.5; n=0; for p in $1; do kill -0 "$p" 2>/dev/null && n=$((n+1)); done; echo $n
}
notify() { # = agent aiNotice (Linux): each desktop session with a user bus, best effort
  for bus in /run/user/*/bus; do [ -S "$bus" ] || continue; uid=$(basename "$(dirname "$bus")"); [ "$uid" = 0 ] && continue
    sudo -n -u "#$uid" env DBUS_SESSION_BUS_ADDRESS="unix:path=$bus" notify-send -- CAIVA "$1" 2>/dev/null && NOTICED=true
  done
}
need_admin() { FILES=''; PROCS=''; STATE=needs_admin; DETAIL='The agentless login has no root rights on this PC (passwordless sudo). Use a login with sudo for it in Discovery > Logins.'; result; }

# ─── input ───
DECODED=$(printf '%s' "$CAIVA_IN" | base64 -d 2>/dev/null)
while IFS= read -r line; do
  k=${line%%=*}; v=${line#*=}
  case "$k" in kind) KIND=$v; continue;; esac
  v=$(printf '%s' "$v" | base64 -d 2>/dev/null) || continue
  case "$k" in name) NAME=$v;; publisher) PUBLISHER=$v;; notice) NOTICE=$v;;
    loc) LOCS=$(add "$LOCS" "$v");; pkg) PKGS=$(add "$PKGS" "$v");; applied) APPLIED=$(add "$APPLIED" "$v");;
    prefix) PREFIX=$v;; expect) EXPECT=$v;; extension|domain) VALS=$(add "$VALS" "$k $v");; esac
done <<EOF
$DECODED
EOF
[ "$(id -u)" = 0 ] && PRIV=true

# ─── browser policy (= agent sw_browser_other.go): our own policy file per installed Chromium-family browser;
#     Firefox policies.json only when there is none or it is the one CAIVA wrote (a marker beside it holds its hash) ───
if [ "$KIND" = browser ]; then
  [ "$PRIV" = true ] || need_admin
  CHROMIUM_ID='^[a-p]{32}$'; FIREFOX_ID='^(\{[0-9a-f-]{36}\}|[a-z0-9._+-]{1,80}@[a-z0-9.-]{1,80})$'
  HOST_RE='^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$'
  while IFS=' ' read -r k v; do [ -n "$k" ] || continue
    case "$k" in
      extension) printf '%s' "$v" | grep -Eq "$CHROMIUM_ID|$FIREFOX_ID" || { DETAIL='Failed on the PC: a value is not a valid site or extension id'; result; } ;;
      domain) [ ${#v} -le 253 ] && printf '%s' "$v" | grep -Eq "$HOST_RE" || { DETAIL='Failed on the PC: a value is not a valid site or extension id'; result; } ;;
    esac
  done <<EOF
$VALS
EOF
  EXT=$(each "$VALS" | awk '$1=="extension"{print $2}' | grep -E "$CHROMIUM_ID" | LC_ALL=C sort)
  DOM=$(each "$VALS" | awk '$1=="domain"{print $2}' | LC_ALL=C sort)
  file=$(printf '%s' "${PREFIX%-}" | tr 'A-Z' 'a-z').json
  case "$file" in *[!a-z0-9._-]*|.json) DETAIL='Failed on the PC: bad prefix'; result;; esac
  exists() { for p in "$@"; do [ -e "$BR_ROOT/$p" ] && return 0; done; return 1; }
  # as root: never follow a link someone left at the temp name (set -C = create it new)
  write() { mkdir -p "$(dirname "$1")" && rm -f "$1.tmp" && (set -C; printf '%s\n' "$2" > "$1.tmp") && chmod 644 "$1.tmp" && mv -f "$1.tmp" "$1"; }
  # the first of our policies another file in the managed folder also sets (Chrome does not merge one across files)
  other_sets() { for f in "$1"/*.json; do [ -f "$f" ] && [ "${f##*/}" != "$file" ] || continue
      for k in $2; do grep -q "\"$k\"" "$f" && { echo "$k"; return; }; done; done; }
  DONE=''   # lines "browser ok" / "browser <error>"
  body=''; keys=''   # only the lists with values: an empty list of ours could replace the organization's own
  [ -n "$EXT" ] && { body="\"ExtensionInstallBlocklist\": $(jarr "$EXT")"; keys=ExtensionInstallBlocklist; }
  [ -n "$DOM" ] && { body="${body:+$body, }\"URLBlocklist\": $(jarr "$DOM")"; keys="$keys URLBlocklist"; }
  body="{$body}"
  for t in "Chrome|etc/opt/chrome/policies/managed|opt/google/chrome" "Edge|etc/opt/edge/policies/managed|opt/microsoft/msedge" \
           "Chromium|etc/chromium/policies/managed|usr/lib/chromium usr/lib/chromium-browser usr/bin/chromium"; do
    b=${t%%|*}; rest=${t#*|}; dir=${rest%%|*}; present=${rest#*|}
    path="$BR_ROOT/$dir/$file"
    if [ -z "$VALS" ] || ! exists $present; then rm -f "$path"; continue; fi
    o=$(other_sets "$BR_ROOT/$dir" "$keys")
    if [ -n "$o" ]; then rm -f "$path"; DONE=$(add "$DONE" "$b it has its own $o policy; add these there"); continue; fi
    [ -n "$keys" ] || { rm -f "$path"; continue; }
    if write "$path" "$body"; then DONE=$(add "$DONE" "$b ok"); else DONE=$(add "$DONE" "$b could not write its policy file"); fi
  done
  FIREFOX=false
  if exists usr/lib/firefox usr/lib64/firefox usr/bin/firefox || [ -z "$VALS" ]; then
    fdir="$BR_ROOT/etc/firefox/policies"; fpol="$fdir/policies.json"; fmark="$fdir/.$(printf '%s' "$PREFIX" | tr 'A-Z' 'a-z')browser"
    ferr=''; ours=false
    if [ -f "$fpol" ]; then
      [ "$(sha256sum "$fpol" | cut -d' ' -f1)" = "$(cat "$fmark" 2>/dev/null)" ] && ours=true
      [ "$ours" = true ] || { [ -n "$DOM" ] && ferr='it has its own policy file; add these sites there'; }
    fi
    if [ -z "$ferr" ]; then
      if [ -z "$DOM" ]; then [ "$ours" = true ] && rm -f "$fpol" "$fmark"
      else
        pats=$(each "$DOM" | while IFS= read -r d; do printf '*://%s/*\n*://*.%s/*\n' "$d" "$d"; done)
        if write "$fpol" "{\"policies\": {\"WebsiteFilter\": {\"Block\": $(jarr "$pats")}}}"; then
          write "$fmark" "$(sha256sum "$fpol" | cut -d' ' -f1)" || ferr='could not write its policy file'
        else ferr='could not write its policy file'; fi
      fi
    fi
    if [ -n "$VALS" ]; then FIREFOX=true; if [ -n "$ferr" ]; then DONE=$(add "$DONE" "Firefox $ferr"); else DONE=$(add "$DONE" "Firefox ok"); fi; fi
  fi
  VALUES_JSON='['; first=1; nblocked=0; nvals=0
  while IFS=' ' read -r k v; do [ -n "$k" ] || continue; nvals=$((nvals+1))
    ok=''; bad=''
    while IFS= read -r line; do [ -n "$line" ] || continue
      b=${line%% *}; e=${line#* }
      [ "$b" = Firefox ] && [ "$k" = extension ] && continue
      if [ "$e" = ok ]; then ok="${ok:+$ok, }$b"; else bad="${bad:+$bad; }$b ($e)"; fi
    done <<EOF2
$(each "$DONE" | LC_ALL=C sort)
EOF2
    if [ "$k" = extension ] && ! printf '%s' "$v" | grep -Eq "$CHROMIUM_ID"; then st=not_supported; dt='Firefox extensions are not blocked in this version.'
    elif [ -z "$ok$bad" ]; then st=not_found; dt='No Chrome, Edge or Firefox on this PC.'
    elif [ -z "$ok" ]; then st=failed; dt="Not blocked: $bad."
    else st=blocked; dt="Blocked in $ok."; nblocked=$((nblocked+1))
      [ -n "$bad" ] && dt="$dt Not in $bad."
      [ "$k" = extension ] && [ "$FIREFOX" = true ] && dt="$dt Firefox: not for this extension."
    fi
    [ "$first" = 1 ] || VALUES_JSON="$VALUES_JSON,"; first=0
    VALUES_JSON="$VALUES_JSON{\"kind\":\"$k\",\"value\":\"$(js "$v")\",\"state\":\"$st\",\"detail\":\"$(js "$dt")\"}"
  done <<EOF
$VALS
EOF
  VALUES_JSON="$VALUES_JSON]"
  STATE=done; DETAIL="Browser policy: $nblocked of $nvals blocked."
  result
fi

# ─── allow again: put back the run bits CAIVA removed, only on the item's own files ───
if [ "$KIND" = unkeep ]; then
  [ "$PRIV" = true ] || need_admin
  left=''; done_files=''
  while IFS= read -r a; do [ -n "$a" ] || continue
    f=${a%:*}; m=${a##*:}
    printf '%s' "$m" | grep -Eq '^[0-7]{3,4}$' && [ -f "$f" ] && [ ! -L "$f" ] && ! never "$f" && mine "$f" || continue
    done_files=$(add "$done_files" "$f")
    x=$(( 0$m & 0111 )); spec=''
    [ $((x & 0100)) -ne 0 ] && spec="${spec}u+x,"; [ $((x & 010)) -ne 0 ] && spec="${spec}g+x,"; [ $((x & 01)) -ne 0 ] && spec="${spec}o+x,"
    [ -z "$spec" ] || chmod "${spec%,}" -- "$f" 2>/dev/null || left=$(add "$left" "$a")
  done <<EOF
$APPLIED
EOF
  PROGRAMS=$(names "$done_files"); OUT_APPLIED=$left
  if [ -n "$left" ]; then STATE=partly; DETAIL='Some program files could not be allowed to run again.'
  else STATE=done; DETAIL='Allowed again: the run permission CAIVA removed was put back.'; fi
  result
fi

# ─── still there, exactly as recorded (= agent swStillThere / swResolve) ───
changed() { STATE=changed; DETAIL="This PC's software list no longer shows it as recorded (removed, moved or updated). Nothing was done."; result; }
[ -n "$LOCS$PKGS" ] || changed
while IFS= read -r l; do [ -n "$l" ] || continue; [ -d "$l" ] || changed; done <<EOF
$LOCS
EOF
while IFS= read -r l; do [ -n "$l" ] || continue
  why=$(locwhy "$l"); [ -n "$why" ] && { STATE=refused; DETAIL="Not done: $why."; result; }
done <<EOF
$LOCS
EOF
PKGFILES=''
for p in $(each "$PKGS"); do
  printf '%s' "$p" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9.+_:-]*$' || { DETAIL="Could not read the package \"$p\": not a package name"; result; }
  pkg_installed "$p" || changed
  pf=$(pkg_programs "$p")
  [ "$pf" = SERVICE ] && { DETAIL="Could not read the package \"$p\": it runs a system service (not stopped in this version)"; result; }
  [ -n "$pf" ] || { DETAIL="Could not read the package \"$p\": no program files found for the package"; result; }
  PKGFILES=$(add "$PKGFILES" "$pf")
done

# ─── the program files of its folders (depth 4, no links, = agent swDirFiles) and what runs from it ───
FILES=$(while IFS= read -r l; do [ -n "$l" ] || continue
    find -P "$l" -maxdepth 4 -type f -perm /111 2>/dev/null | while IFS= read -r f; do
      case "$(basename -- "$f" | tr 'A-Z' 'a-z')" in unins*|uninstall*) continue;; esac
      never "$f" || protected "$f" || printf '%s\n' "$f"; done
  done <<EOF | LC_ALL=C sort -u | head -n $MAX_FILES
$LOCS
EOF
)
PROCS=$(running)
NPIDS=$(each "$PROCS" | wc -l | tr -d ' ')
NFILES=$(each "$FILES" | wc -l | tr -d ' ')

# ─── uninstall (= agent sw_uninstall_other.go): exactly its own packages, dpkg -r / rpm -e, never essential ones ───
dpkg_all() { # $1 = yes: every package installed; no: none is
  for p in $(each "$PKGS"); do
    st=no; [ "$(dpkg-query -W -f='${Status}' "$p" 2>/dev/null)" = 'install ok installed' ] && st=yes
    [ "$st" = "$1" ] || return 1; done; return 0
}
rpm_all() { for p in $(each "$PKGS"); do st=no; rpm -q "$p" >/dev/null 2>&1 && st=yes; [ "$st" = "$1" ] || return 1; done; return 0; }
UTOOL=''; UST=''; UWHY=''
pkg_guard() { # $1 package, $2 dpkg|rpm: why it is never uninstalled (system files, security tool, agent), else nothing
  if [ "$2" = rpm ]; then fl=$(rpm -ql "$1" 2>/dev/null); else fl=$(dpkg -L "$1" 2>/dev/null); fi
  sysf=$(printf '%s\n' "$fl" | grep -E '^/(bin|sbin|usr/sbin|lib|lib32|lib64|boot|usr/lib/systemd)/' | head -n 1)
  [ -n "$sysf" ] && { echo "Not done: \"$1\" installs system files ($sysf), so it is not uninstalled."; return; }
  printf '%s\n' "$fl" | grep '^/' | while IFS= read -r f; do protected "$f" && { guard_why "$(basename -- "$f")"; break; }; done
}
guard_why() { echo "Not done: its files include \"$1\", a security tool or the CAIVA agent, which CAIVA never removes."; }
uninst_find() {
  while IFS= read -r l; do [ -n "$l" ] || continue
    g=$(find -P "$l" -maxdepth 4 -type f 2>/dev/null | while IFS= read -r f; do protected "$f" && { basename -- "$f"; break; }; done)
    [ -n "$g" ] && { UST=refused; UWHY=$(guard_why "$g"); return; }
  done <<EOF
$LOCS
EOF
  if [ -z "$PKGS" ]; then UST=not_supported; UWHY='It is not from a package on this PC (installed from a file or a script), so there is no clean uninstall. Keep it stopped instead.'; return; fi
  if command -v dpkg-query >/dev/null 2>&1 && dpkg_all yes; then
    for p in $(each "$PKGS"); do
      [ "$(dpkg-query -W -f='${Essential}' "$p" 2>/dev/null)" = yes ] && { UST=refused; UWHY="Not done: \"$p\" is an essential system package."; return; }
      w=$(pkg_guard "$p" dpkg); [ -n "$w" ] && { UST=refused; UWHY=$w; return; }
    done
    UTOOL=dpkg; UNINSTALL="dpkg -r $(each "$PKGS" | tr '\n' ' ' | sed 's/ $//')"; return
  fi
  if command -v rpm >/dev/null 2>&1 && rpm_all yes; then
    for p in $(each "$PKGS"); do w=$(pkg_guard "$p" rpm); [ -n "$w" ] && { UST=refused; UWHY=$w; return; }; done
    UTOOL=rpm; UNINSTALL="rpm -e $(each "$PKGS" | tr '\n' ' ' | sed 's/ $//')"; return; fi
  UST=changed; UWHY="Its package ($(each "$PKGS" | tr '\n' ',' | sed 's/,$//; s/,/, /g')) is not installed on this PC any more, so nothing was run."
}
uninst_check() { # = agent swUninstallCheck: up to 2 minutes until gone, nothing of it runs, no program file left
  until=$(( $(date +%s) + ${UNINST_SETTLE:-120} ))
  while :; do
    GONE=no; if [ "$UTOOL" = rpm ]; then rpm_all no && GONE=yes; else dpkg_all no && GONE=yes; fi
    LEFTP=0; for p in $PIDS; do kill -0 "$p" 2>/dev/null && LEFTP=$((LEFTP+1)); done
    for d in /proc/[0-9]*; do exe=$(readlink "$d/exe" 2>/dev/null) || continue; exe=${exe% (deleted)}
      case " $PIDS " in *" ${d#/proc/} "*) continue;; esac
      while IFS= read -r l; do [ -n "$l" ] && inloc "$exe" "$l" && LEFTP=$((LEFTP+1)); done <<EOF
$LOCS
EOF
    done
    LEFTF=0; while IFS= read -r l; do [ -n "$l" ] && [ -d "$l" ] || continue
      LEFTF=$((LEFTF + $(find -P "$l" -maxdepth 4 -type f -perm /111 2>/dev/null | grep -civE '/(unins|uninstall)[^/]*$')))
    done <<EOF
$LOCS
EOF
    { [ "$GONE" = yes ] && [ "$LEFTP" -eq 0 ] && [ "$LEFTF" -eq 0 ]; } && return
    [ "$(date +%s)" -ge "$until" ] && return
    sleep 5
  done
}

if [ "$KIND" = preview ]; then
  STATE=done; PROGRAMS=$(names "$(each "$PROCS" | cut -d' ' -f2-; each "$FILES")")
  DETAIL="Stop would end $NPIDS running program(s); keep stopped would act on $NFILES program file(s). Nothing was changed."
  uninst_find; [ -n "$UST" ] && { UNINSTALL=''; UNINSTALL_WHY=$UWHY; }
  result
fi
[ "$KIND" = stop ] || [ "$KIND" = keep ] || [ "$KIND" = uninstall ] || { STATE=not_supported; DETAIL="Unknown action $KIND."; result; }
[ "$PRIV" = true ] || need_admin

if [ "$KIND" = uninstall ]; then
  FILES=''; uninst_find
  [ -n "$UST" ] && { UNINSTALL=''; PROCS=''; STATE=$UST; DETAIL=$UWHY; result; }
  if [ -z "$EXPECT" ] || [ "$UNINSTALL" != "$EXPECT" ]; then
    PROCS=''; STATE=changed; DETAIL="Not run: the uninstall command on this PC is now \"$UNINSTALL\", not the one that was checked. Check on the PC again."; result
  fi
  PIDS=$(each "$PROCS" | awk '{print $1}' | tr '\n' ' ')
  PROGRAMS=$(names "$(each "$PROCS" | cut -d' ' -f2-)")
  if [ "$NPIDS" -gt 0 ]; then stop_pids "$PIDS" >/dev/null; STOPPED=$NPIDS; [ -n "$NOTICE" ] && notify "$NOTICE"; fi
  PROCS=''
  # shellcheck disable=SC2086 # the package names were checked above (no spaces or shell characters)
  # on timeout: TERM first (a KILL mid-transaction can break the package database), KILL 30 s later
  OUT=$(DEBIAN_FRONTEND=noninteractive LC_ALL=C timeout -k 30 600 $UNINSTALL </dev/null 2>&1); code=$?
  { [ "$code" = 124 ] || [ "$code" = 137 ]; } && { STATE=failed; DETAIL='The uninstaller did not finish in 10 minutes and was ended.'; result; }
  EXIT_CODE=$code
  uninst_check
  if [ "$GONE" = yes ] && [ "$LEFTP" -eq 0 ] && [ "$LEFTF" -eq 0 ]; then STATE=done; DETAIL="Uninstalled (exit code $code)."
  elif [ "$GONE" = yes ]; then STATE=partly; DETAIL="Uninstalled (exit code $code), but $LEFTF program file(s) are left in its folder and $LEFTP of its programs still run."
  else
    STATE=failed; DETAIL="The uninstaller ended with exit code $code, but it is still installed."
    tail=$(printf '%s' "$OUT" | tr -s '[:space:]' ' ' | sed 's/^ //; s/ $//')
    [ ${#tail} -gt 500 ] && tail="…$(printf '%s' "$tail" | tail -c 500)"
    [ -n "$tail" ] && DETAIL="$DETAIL Output: $tail"
  fi
  result
fi

# ─── stop (both kinds) ───
PIDS=$(each "$PROCS" | awk '{print $1}' | tr '\n' ' ')
STILL=0; [ "$NPIDS" -gt 0 ] && STILL=$(stop_pids "$PIDS")
STOPPED=$((NPIDS - STILL))
PROGRAMS=$(names "$(each "$PROCS" | cut -d' ' -f2-)")
[ "$STOPPED" -gt 0 ] && [ -n "$NOTICE" ] && notify "$NOTICE"
KEEP_FILES=$FILES; FILES=''; PROCS=''
if [ "$KIND" = stop ]; then
  if [ "$NPIDS" -eq 0 ]; then STATE=not_found; DETAIL='Not running on this PC now.'
  elif [ "$STILL" -gt 0 ]; then STATE=partly; DETAIL="$STILL of $NPIDS programs are still running."
  else STATE=done; fi
  result
fi

# ─── keep stopped: remove the run permission of each own program file (its first-seen mode kept for allow again) ───
[ -n "$LOCS" ] || { STATE=refused; DETAIL='Not done: keep stopped acts on its own install folder, and this PC recorded none.'; result; }
failed=0; n=0; seen=''
while IFS= read -r a; do [ -n "$a" ] || continue        # files an earlier pass changed keep their original mode
  f=${a%:*}; m=${a##*:}
  printf '%s' "$m" | grep -Eq '^[0-7]{3,4}$' && [ -f "$f" ] && [ ! -L "$f" ] && ! never "$f" && mine "$f" || continue
  n=$((n+1)); seen=$(add "$seen" "$f")
  if chmod a-x -- "$f" 2>/dev/null; then OUT_APPLIED=$(add "$OUT_APPLIED" "$f:$m"); else failed=$((failed+1)); fi
done <<EOF
$APPLIED
EOF
while IFS= read -r f; do [ -n "$f" ] || continue
  printf '%s\n' "$seen" | grep -qxF -- "$f" && continue
  m=$(stat -c '%a' -- "$f" 2>/dev/null) || continue
  n=$((n+1))
  if chmod a-x -- "$f" 2>/dev/null; then OUT_APPLIED=$(add "$OUT_APPLIED" "$f:$m"); else failed=$((failed+1)); fi
done <<EOF
$KEEP_FILES
EOF
PROGRAMS=$(names "$(each "$PROGRAMS"; each "$OUT_APPLIED" | sed 's/:[0-7]*$//')")
if [ "$n" -eq 0 ]; then STATE=not_found; DETAIL='No program file found in its install folder.'
elif [ "$failed" -gt 0 ]; then STATE=partly; DETAIL="$failed of $n program files could not be kept from running."
else STATE=done; DETAIL="Stopped $STOPPED; $n program file(s) can no longer run."; fi
result
