# CAIVA: an in-depth, read-only look at EVERY app bundle on a Mac (agent 1.3.6 or later and the credentialed SSH scan run
# this same file; it must pass ssh_runner._is_command_safe, so a redirect target is followed by a space, never by ";").
# Tab-separated tagged lines; the server joins them per app:
#   APP name path bundle_id version | ICON name png-b64 | SIG path signer team | LST pid port | PROC pid exe | LAUNCH plist program
#   DIR name path entries | ITEM name path entry | CFG name path kb date b64
# shortcut: untested on real macOS hardware in this build (no Mac in the lab); parsing is tolerant of missing lines.
lsof -nP -iTCP -sTCP:LISTEN -Fpn 2>/dev/null | awk '/^p/{p=substr($0,2)} /^n/{n=split($0,a,":"); print "LST\t" p "\t" a[n]}'
ps -axo pid=,comm= 2>/dev/null | awk '{p=$1; $1=""; sub(/^ /,""); print "PROC\t" p "\t" $0}'
for f in /Library/LaunchDaemons/*.plist /Library/LaunchAgents/*.plist /Users/*/Library/LaunchAgents/*.plist; do
  [ -f "$f" ] || continue
  prog="$(plutil -extract Program raw -o - "$f" 2>/dev/null )"; [ -n "$prog" ] || prog="$(plutil -extract ProgramArguments.0 raw -o - "$f" 2>/dev/null )"
  printf 'LAUNCH\t%s\t%s\n' "$f" "$prog"
done
red() { perl -0777 -pe 's/-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----/-----PRIVATE KEY ***-----/gs; s/(bearer\s+)[A-Za-z0-9._\-]{12,}/$1***/gi; s/(?<![\w:\/.\-])((?:["\x27])?[\w.\-]*(?:pass(?:word|wd)?|pwd|secret|token|api[_\-]?key|apikey|private[_\-]?key|access[_\-]?key|credential|auth|session|cookie|conn(?:ection)?[_\-]?string)[\w.\-]*(?:["\x27])?\s*[:=]\s*)("[^"]*"|\x27[^\x27]*\x27|[^\s,;}<]+)/$1"***"/gim; s/(:\/\/[^:\/\s]+:)[^@\s]+@/$1***@/g; s/(?=[A-Za-z0-9+\/_\-]*\d)(?=[A-Za-z0-9+\/_\-]*[A-Za-z])[A-Za-z0-9+\/_\-]{40,}={0,2}/***/g' 2>/dev/null ; }
noread='cred|secret|token|passw|auth|cookie|session|key|cache|history|\.pem$|\.p12$|wallet|vault'
cfg() { # name path [plist]
  [ -f "$2" ] || return 0
  kb=$(( ($(wc -c < "$2" 2>/dev/null ) + 1023) / 1024 )); dt="$(date -r "$(stat -f %m "$2" 2>/dev/null )" +%F 2>/dev/null )"; b=''
  if [ "$kb" -le 64 ] && ! printf '%s' "${2##*/}" | grep -qiE "$noread" ; then
    if [ "$3" = plist ]; then b="$(plutil -convert json -o - "$2" 2>/dev/null | red | head -c 3000 | base64 | tr -d '\n')"
    elif grep -Iq . "$2" 2>/dev/null ; then b="$(red < "$2" | head -c 3000 | base64 | tr -d '\n')"; fi
  fi
  printf 'CFG\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$kb" "$dt" "$b"
}
for a in /Applications/*.app /Applications/*/*.app /Users/*/Applications/*.app; do
  [ -d "$a" ] || continue
  i="$a/Contents/Info.plist"; n="$(basename "$a" .app)"
  id="$(plutil -extract CFBundleIdentifier raw -o - "$i" 2>/dev/null )"; v="$(plutil -extract CFBundleShortVersionString raw -o - "$i" 2>/dev/null )"
  printf 'APP\t%s\t%s\t%s\t%s\n' "$n" "$a" "$id" "$v"
  ic="$(plutil -extract CFBundleIconFile raw -o - "$i" 2>/dev/null )"; [ -n "$ic" ] || ic="$(plutil -extract CFBundleIconName raw -o - "$i" 2>/dev/null )"
  if [ -n "$ic" ]; then case "$ic" in *.icns) ;; *) ic="$ic.icns";; esac
    [ -f "$a/Contents/Resources/$ic" ] && b="$(sips -s format png -Z 32 "$a/Contents/Resources/$ic" --out /dev/stdout 2>/dev/null | base64 | tr -d '\n')" && [ -n "$b" ] && printf 'ICON\t%s\t%s\n' "$n" "$b"
  fi
  s="$(codesign -dv --verbose=2 "$a" 2>&1 | awk -F= '/^Authority=/{if(!x)x=$2} /^TeamIdentifier=/{t=$2} END{print x "\t" t}')"
  printf 'SIG\t%s\t%s\n' "$a" "$s"
  plutil -extract CFBundleDocumentTypes json -o - "$i" 2>/dev/null | grep -o '"[A-Za-z0-9]\{1,8\}"' | head -20 | tr -d '"' | while read -r e; do printf 'EXT\t%s\t.%s\n' "$n" "$e"; done
  for h in /Users/*; do
    for d in "$h/Library/Application Support/$n" "$h/Library/Application Support/$id" "$h/.$(printf '%s' "$n" | tr 'A-Z ' 'a-z-')"; do
      [ -n "$id" ] || [ "$d" != "$h/Library/Application Support/" ] || continue
      [ -d "$d" ] || continue
      printf 'DIR\t%s\t%s\t%s\n' "$n" "$d" "$(ls -A "$d" 2>/dev/null | wc -l | tr -d ' ')"
      ls -A "$d" 2>/dev/null | head -25 | while read -r e; do printf 'ITEM\t%s\t%s\t%s\n' "$n" "$d" "$e"; done
      find "$d" -maxdepth 1 -type f -size -65k 2>/dev/null | grep -E '\.(conf|cfg|ini|json|ya?ml|toml|properties|xml|plist|config)$' | head -3 | while read -r f; do case "$f" in *.plist) cfg "$n" "$f" plist;; *) cfg "$n" "$f";; esac; done
    done
    [ -n "$id" ] && cfg "$n" "$h/Library/Preferences/$id.plist" plist
  done
done
# Browser extensions per user and profile, for Shadow AI (same shape as the Windows / Linux browser read). Read-only and
# bounded (20 profiles a browser, 200 extensions a profile); no paths or file contents are printed.
#   BPROF browser (its data folder exists) | BEXT browser user profile id version name
bmsg() { # extension-folder raw-name: a __MSG_x__ name from the extension's own messages (default locale, then English)
  case "$2" in __MSG_*__) ;; *) printf '%s' "$2"; return 0;; esac
  k="${2#__MSG_}"; k="${k%__}"; dl="$(plutil -extract default_locale raw -o - "$1/manifest.json" 2>/dev/null )"
  for l in "$dl" en en_US en_GB; do
    [ -n "$l" ] && [ -f "$1/_locales/$l/messages.json" ] || continue
    for kk in "$k" "$(printf '%s' "$k" | tr 'A-Z' 'a-z')"; do
      m="$(plutil -extract "$kk.message" raw -o - "$1/_locales/$l/messages.json" 2>/dev/null )"
      [ -n "$m" ] && { printf '%s' "$m"; return 0; }
    done
  done
  printf '%s' "$2"
}
bext() {
  for h in /Users/*; do
    [ -d "$h/Library" ] || continue
    u="${h##*/}"
    for b in "chrome|Google/Chrome" "edge|Microsoft Edge" "brave|BraveSoftware/Brave-Browser" "vivaldi|Vivaldi" "chromium|Chromium" "opera|com.operasoftware.Opera"; do
      key="${b%%|*}"; base="$h/Library/Application Support/${b#*|}"
      [ -d "$base" ] || continue
      printf 'BPROF\t%s\n' "$key"
      np=0
      for x in "$base"/*/Extensions "$base"/Extensions; do
        [ -d "$x" ] || continue
        np=$((np + 1)); [ "$np" -le 20 ] || break
        p="${x%/Extensions}"; p="${p##*/}"
        ls "$x" 2>/dev/null | grep -E '^[a-p]{32}$' | head -200 | while read -r id; do
          vd="$(ls -d "$x/$id"/*/ 2>/dev/null | tail -1)"; vd="${vd%/}"
          [ -f "$vd/manifest.json" ] || continue
          n="$(plutil -extract name raw -o - "$vd/manifest.json" 2>/dev/null )"
          printf 'BEXT\t%s\t%s\t%s\t%s\t%s\t%s\n' "$key" "$u" "$p" "$id" "${vd##*/}" "$(bmsg "$vd" "$n" | tr '\t\n' '  ' | head -c 200)"
        done
      done
    done
    fb="$h/Library/Application Support/Firefox/Profiles"
    [ -d "$fb" ] || continue
    printf 'BPROF\tfirefox\n'
    np=0
    for x in "$fb"/*/extensions.json; do
      [ -f "$x" ] || continue
      np=$((np + 1)); [ "$np" -le 20 ] || break
      p="${x%/extensions.json}"; p="${p##*/}"; i=0
      while [ "$i" -lt 200 ]; do
        id="$(plutil -extract "addons.$i.id" raw -o - "$x" 2>/dev/null )"; [ -n "$id" ] || break
        t="$(plutil -extract "addons.$i.type" raw -o - "$x" 2>/dev/null )"; lc="$(plutil -extract "addons.$i.location" raw -o - "$x" 2>/dev/null )"
        if [ "$t" = extension ]; then case "$lc" in app-builtin|app-system-*) ;; *)
          printf 'BEXT\tfirefox\t%s\t%s\t%s\t%s\t%s\n' "$u" "$p" "$id" "$(plutil -extract "addons.$i.version" raw -o - "$x" 2>/dev/null )" \
            "$(plutil -extract "addons.$i.defaultLocale.name" raw -o - "$x" 2>/dev/null | tr '\t\n' '  ' | head -c 200)";;
        esac; fi
        i=$((i + 1))
      done
    done
  done
}
bext
true
