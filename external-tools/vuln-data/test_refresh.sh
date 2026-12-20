#!/usr/bin/env bash
# Checks refresh.sh with tiny bundles and a stand-in for docker. Linux, as root (it mounts a 64 MB test disk).
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; t="$(mktemp -d)"; disk="$t/disk"; mkdir "$disk" "$t/bin"
mount -t tmpfs -o size=64m tmpfs "$disk"; trap 'umount "$disk"; rm -rf "$t"' EXIT
export AVA_VULNDATA="$disk/vd" KEEP_FREE_MB=10 PATH="$t/bin:$PATH"
cat > "$t/bin/docker" <<'D'
#!/bin/sh
[ -z "${SLOW:-}" ] || sleep "$SLOW"
case "$*" in *grype-cache*) [ -n "${GRYPE_BAD:-}" ] || echo '"id":"CVE-2022-0001"';; *) [ -n "${TRIVY_BAD:-}" ] || echo '"VulnerabilityID": "CVE-2022-0001"';; esac
D
chmod +x "$t/bin/docker"
bundle() {   # bundle <version> [MB of data]
  local d="$t/src-$1"; mkdir -p "$d"/grype/6 "$d"/trivy/db "$d"/trivy/java-db
  head -c "$((${2:-5} * 1048576))" /dev/urandom > "$d/grype/6/vulnerability.db"; echo "$1" | tee "$d/trivy/db/trivy.db" > "$d/trivy/java-db/trivy-java.db"
  echo "$1" > "$d/VERSION"; echo "${2:-5}" > "$d/SIZE_MB"; printf '"databases": {\n"grype": {"schema": 6, "built": "%s"},\n' "$1" > "$d/manifest.json"
  (cd "$d" && find . -type f ! -name SHA256SUMS -exec sha256sum {} + > SHA256SUMS)
  pack "$1"
}
pack() { tar -C "$t/src-$1" -czf "$t/$1.tar.gz" ./SIZE_MB ./VERSION ./manifest.json ./SHA256SUMS ./grype ./trivy ${2:-}; (cd "$t" && sha256sum "$1.tar.gz" > "$1.tar.gz.sha256"); }
live() { cat "$AVA_VULNDATA/current/VERSION" 2>/dev/null || echo none; }
refresh() { bash "$here/refresh.sh" "$@" > "$t/log" 2>&1; }
fails=0
check() { if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "WRONG $1: got '$2', expected '$3'"; sed 's/^/        /' "$t/log"; fails=$((fails + 1)); fi; }
refused() { refresh "${@:2}"; check "$1: refused" "$([ $? -ne 0 ] && echo yes)" yes; check "$1: live data unchanged" "$(live)" "$want"
            check "$1: nothing left behind" "$(ls -A "$AVA_VULNDATA/releases" 2>/dev/null | grep -c incoming)" 0; }

for v in v1 v2 v3; do bundle "$v"; done; bundle big 60
want=none
GRYPE_BAD=1 refused "first install, grype finds nothing" "$t/v1.tar.gz"
refresh "$t/v1.tar.gz"; check "first install" "$(live)" v1
refresh --rollback; check "no previous version to go back to" "$(live)" v1
refresh "$t/v2.tar.gz"; check "refresh" "$(live)" v2
refresh "$t/v2.tar.gz"; check "same bundle again" "$? $(live)" "0 v2"
refresh --rollback; check "rollback" "$(live)" v1
refresh --rollback; check "and forward again" "$(live)" v2
want=v2
cp "$t/v3.tar.gz" "$t/cut.tar.gz"; cp "$t/v3.tar.gz.sha256" "$t/cut.tar.gz.sha256"; truncate -s -100 "$t/cut.tar.gz"
refused "bundle cut off" "$t/cut.tar.gz"
refused "no sha256 file" "$t/src-v3/VERSION"
TRIVY_BAD=1 refused "trivy finds nothing" "$t/v3.tar.gz"
refused "not enough space" "$t/big.tar.gz"
KEEP_FREE_MB=-100 refused "disk really full while unpacking" "$t/big.tar.gz"
bundle evil; echo changed >> "$t/src-evil/trivy/db/trivy.db"; pack evil; refused "a file differs from its sha256" "$t/evil.tar.gz"
bundle extra; echo x > "$t/src-extra/extra"; pack extra ./extra; refused "a file that is not in the list" "$t/extra.tar.gz"
bundle num; echo "a[\$(touch $t/ran)]" > "$t/src-num/SIZE_MB"; pack num; refused "code instead of the size" "$t/num.tar.gz"; check "that code did not run" "$(ls "$t/ran" 2>/dev/null)" ""
bundle dots; echo .. > "$t/src-dots/VERSION"; (cd "$t/src-dots" && find . -type f ! -name SHA256SUMS -exec sha256sum {} + > SHA256SUMS); pack dots; refused "version is .." "$t/dots.tar.gz"
bundle link; ln -sf /etc/passwd "$t/src-link/trivy/x"; pack link; refused "a link in the bundle" "$t/link.tar.gz"
SLOW=3 refresh "$t/v3.tar.gz" & sleep 1
bash "$here/refresh.sh" "$t/v3.tar.gz" > "$t/log2" 2>&1; check "second run at the same time is refused" "$? $(grep -c 'another refresh' "$t/log2")" "1 1"
pkill -9 -P $! ; kill -9 $! 2>/dev/null; wait 2>/dev/null; sleep 4
check "killed while checking: live data unchanged" "$(live)" v2
exec 8< "$AVA_VULNDATA/current/trivy/db/trivy.db"                      # a scan that is running
refresh "$t/v3.tar.gz"; check "works after a killed run" "$? $(live) $(ls -A "$AVA_VULNDATA/releases" | tr '\n' ' ')" "0 v3 v2 v3 "
check "a running scan keeps its data" "$(cat <&8)" v2
exec 8<&-
bundle v4; refresh "$t/v4.tar.gz"; check "two versions are kept" "$(ls -A "$AVA_VULNDATA/releases" | tr '\n' ' ')" "v3 v4 "
for n in 1 2; do                                                         # damaged, repaired, damaged again
  echo x >> "$AVA_VULNDATA/current/trivy/db/trivy.db"; refresh "$t/v4.tar.gz"
  check "repair $n: data is good again" "$? $(cat "$AVA_VULNDATA/current/trivy/db/trivy.db")" "0 v4"
  check "repair $n: the version before stays" "$(cat "$AVA_VULNDATA/previous/VERSION") $(ls -A "$AVA_VULNDATA/releases" | wc -l)" "v3 2"
  refresh "$t/v4.tar.gz"; check "repair $n: nothing left to repair" "$? $(grep -c undamaged "$t/log")" "0 1"
done
rm "$AVA_VULNDATA/current/manifest.json"; TRIVY_BAD=1 refresh "$t/v4.tar.gz"; check "a repair that fails changes nothing" "$? $(live)" "1 v4"
refresh "$t/v4.tar.gz"; check "a missing file is repaired too" "$(ls "$AVA_VULNDATA/current/manifest.json" | wc -l)" 1

echo; [ "$fails" = 0 ] && echo "all checks passed" || { echo "$fails wrong"; exit 1; }
