# CAIVA: an in-depth, read-only look at EVERY installed package (agent 1.3.6 or later and the credentialed SSH scan run
# this same file; it must pass ssh_runner._is_command_safe, so a redirect target is followed by a space, never by ";").
# Tab-separated tagged lines; the server joins them per package:
#   LST pid port | PROC pid exe | UNIT unit state | ACT unit | F pkg kind path | ICON pkg png-b64 | DIR pkg path entries | CFG pkg path kb date b64
# Small config files under the package's own /etc paths and data folders are sent with every secret value replaced
# by *** (perl is needed for that; without it files are listed, never read). User documents are never read.
T="$(printf '\t')"
ss -ltnpH 2>/dev/null | awk '{n=split($4,a,":"); s=$0; while (match(s, /pid=[0-9]+/)) { print "LST\t" substr(s,RSTART+4,RLENGTH-4) "\t" a[n]; s=substr(s,RSTART+RLENGTH) } }'
for d in /proc/[0-9]*; do e="$(readlink "$d/exe" 2>/dev/null )"; [ -n "$e" ] && printf 'PROC\t%s\t%s\n' "${d#/proc/}" "$e"; done
systemctl list-unit-files --type=service --no-legend --no-pager 2>/dev/null | awk '{print "UNIT\t" $1 "\t" $2}'
systemctl list-units --type=service --state=running --no-legend --no-pager 2>/dev/null | awk '{u=$1; if (u=="*" || u=="●") u=$2; print "ACT\t" u}'
# each package's own files: binaries, /etc files, systemd units, desktop launchers (file types)
pick='{ p=$1; f=$2; k="";
  if (f ~ /^\/(usr\/)?s?bin\/[^\/]+$/ || f ~ /^\/opt\/.*\/bin\/[^\/]+$/) k="bin";
  else if (f ~ /^\/etc\/.+[^\/]$/) k="etc";
  else if (f ~ /\.service$/ && f ~ /systemd/) k="unit";
  else if (f ~ /^\/usr\/share\/applications\/.*\.desktop$/) k="desktop";
  if (k=="") next; c[p SUBSEP k]++; lim=(k=="etc")?12:8; if (c[p SUBSEP k] <= lim) print "F\t" p "\t" k "\t" f }'
if [ -d /var/lib/dpkg/info ]; then
  for l in /var/lib/dpkg/info/*.list; do p="${l##*/}"; p="${p%.list}"; p="${p%%:*}"; awk -v p="$p" '{print p "\t" $0}' "$l"; done | awk -F "$T" "$pick"
elif [ -n "$(command -v rpm)" ]; then
  rpm -qa --qf '[%{NAME}\t%{FILENAMES}\n]' 2>/dev/null | awk -F "$T" "$pick"
fi
# each package's own icon, from its launcher: ICON pkg b64 (PNG only, at most 32 KB)
icon() { # pkg desktop-file
  n="$(sed -n 's/^Icon=//p' "$2" 2>/dev/null | head -1)"; [ -n "$n" ] || return 0
  for f in "$n" "/usr/share/icons/hicolor/48x48/apps/$n.png" "/usr/share/icons/hicolor/32x32/apps/$n.png" "/usr/share/icons/hicolor/64x64/apps/$n.png" "/usr/share/pixmaps/$n.png"; do
    case "$f" in *.png) ;; *) continue;; esac
    if [ -f "$f" ] && [ "$(wc -c < "$f")" -le 32768 ]; then printf 'ICON\t%s\t%s\n' "$1" "$(base64 < "$f" | tr -d '\n')"; return 0; fi
  done
}
if [ -d /var/lib/dpkg/info ]; then
  for l in /var/lib/dpkg/info/*.list; do d="$(grep -m1 '^/usr/share/applications/.*\.desktop$' "$l" 2>/dev/null )"; [ -n "$d" ] || continue; p="${l##*/}"; p="${p%.list}"; icon "${p%%:*}" "$d"; done
elif [ -n "$(command -v rpm)" ]; then
  rpm -qa --qf '[%{NAME}\t%{FILENAMES}\n]' 2>/dev/null | grep -E "$T/usr/share/applications/.*\.desktop$" | awk -F "$T" '!s[$1]++' | while IFS="$T" read -r p d; do icon "$p" "$d"; done
fi
# small config files: listed always, read (redacted) only with perl
red() { perl -0777 -pe 's/-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----/-----PRIVATE KEY ***-----/gs; s/(bearer\s+)[A-Za-z0-9._\-]{12,}/$1***/gi; s/(?<![\w:\/.\-])((?:["\x27])?[\w.\-]*(?:pass(?:word|wd)?|pwd|secret|token|api[_\-]?key|apikey|private[_\-]?key|access[_\-]?key|credential|auth|session|cookie|conn(?:ection)?[_\-]?string)[\w.\-]*(?:["\x27])?\s*[:=]\s*)("[^"]*"|\x27[^\x27]*\x27|[^\s,;}<]+)/$1"***"/gim; s/(:\/\/[^:\/\s]+:)[^@\s]+@/$1***@/g; s/(?=[A-Za-z0-9+\/_\-]*\d)(?=[A-Za-z0-9+\/_\-]*[A-Za-z])[A-Za-z0-9+\/_\-]{40,}={0,2}/***/g' "$1" 2>/dev/null ; }
noread='cred|secret|token|passw|shadow|gshadow|auth|cookie|session|key|cache|history|\.pem$|\.crt$|\.p12$|\.pfx$|wallet|vault|sudoers'
cfg() { # pkg path
  [ -f "$2" ] || return 0
  kb=$(( ($(wc -c < "$2" 2>/dev/null ) + 1023) / 1024 )); dt="$(date -r "$2" +%F 2>/dev/null )"; b=''
  if [ "$kb" -le 64 ] && [ -n "$(command -v perl)" ] && ! printf '%s' "${2##*/}" | grep -qiE "$noread" && grep -Iq . "$2" 2>/dev/null ; then
    b="$(red "$2" | head -c 3000 | base64 | tr -d '\n')"; fi
  printf 'CFG\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$kb" "$dt" "$b"
}
if [ -d /var/lib/dpkg/info ]; then
  for l in /var/lib/dpkg/info/*.list; do p="${l##*/}"; p="${p%.list}"; p="${p%%:*}"; grep -E '^/etc/.+\.(conf|cfg|ini|json|ya?ml|toml|properties|xml|rc|config|policy)$' "$l" 2>/dev/null | head -4 | while read -r f; do cfg "$p" "$f"; done; done
elif [ -n "$(command -v rpm)" ]; then
  rpm -qa --qf '[%{NAME}\t%{FILENAMES}\n]' 2>/dev/null | grep -E "$T/etc/.+\.(conf|cfg|ini|json|ya?ml|toml|properties|xml|rc|config|policy)$" | awk -F "$T" '{c[$1]++; if (c[$1]<=4) print}' | while IFS="$T" read -r p f; do cfg "$p" "$f"; done
fi
# data folders named after a package: /var/lib, /opt, each home's ~/.config and dot-folder
if [ -d /var/lib/dpkg/info ]; then pk="$(ls /var/lib/dpkg/info/ | sed -n 's/^\([^:]*\)\(:[^.]*\)\{0,1\}\.list$/\1/p')"; else pk="$(rpm -qa --qf '%{NAME}\n' 2>/dev/null )"; fi
for p in $pk; do
  for d in "/var/lib/$p" "/opt/$p" /home/*/.config/"$p" /root/.config/"$p" /home/*/."$p" /root/."$p"; do
    [ -d "$d" ] || continue
    printf 'DIR\t%s\t%s\t%s\n' "$p" "$d" "$(ls -A "$d" 2>/dev/null | wc -l)"
    ls -A "$d" 2>/dev/null | head -25 | while read -r n; do printf 'ITEM\t%s\t%s\t%s\n' "$p" "$d" "$n"; done
    find "$d" -maxdepth 1 -type f -size -65k 2>/dev/null | grep -E '\.(conf|cfg|ini|json|ya?ml|toml|properties|xml|rc|config)$' | head -3 | while read -r f; do cfg "$p" "$f"; done
  done
done
true
