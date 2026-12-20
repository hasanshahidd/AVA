#!/usr/bin/env bash
# Install, or go back from, a CVE data bundle for grype and trivy. Needs no internet. Run as root on the docker host.
#   refresh.sh ava-vulndata-<date>.tar.gz   check, unpack next to the live data, try it, switch in one step
#   refresh.sh --rollback                   swap back to the previous version
#   refresh.sh --status
# Scans that are running keep the data they started with; the next scan uses the new one. No restart needed.
set -euo pipefail
ROOT="${AVA_VULNDATA:-/opt/ava-vulndata}"
KEEP_FREE_MB="${KEEP_FREE_MB:-8192}"                             # left for the daily backups after the data is in
say() { echo "vuln-data: $*"; }
die() { echo "vuln-data: ERROR: $*. Nothing was changed." >&2; exit 1; }
point() { ln -sfn "releases/$2" "$ROOT/.$1.new" && mv -T "$ROOT/.$1.new" "$ROOT/$1"; }      # rename = one step
name_of() { [ -L "$ROOT/$1" ] && basename "$(readlink "$ROOT/$1")" || true; }
status() {
  for l in current previous; do
    n="$(name_of $l)"; [ -n "$n" ] || { say "$l: none"; continue; }
    say "$l: $n"; grep -oE '"[a-z/-]+": \{"schema": [0-9]+, "built": "[^"]+"' "$ROOT/releases/$n/manifest.json" | tr -d '{"' | sed 's/^/    /' || true
  done
}

[ $# -eq 1 ] || { sed -n '2,6p' "$0"; exit 2; }
[ "$1" = --status ] && { status; exit 0; }
[ "$(id -u)" = 0 ] || die "run this as root"
mkdir -p "$ROOT/releases"
exec 9>"$ROOT/.lock"; flock -n 9 || die "another refresh is running"

if [ "$1" = --rollback ]; then
  cur="$(name_of current)"; prev="$(name_of previous)"
  [ -n "$prev" ] && [ -d "$ROOT/releases/$prev" ] || die "there is no previous version"
  point current "$prev"; point previous "$cur"; status; exit 0
fi

bundle="$1"
[ -f "$bundle" ] && [ -f "$bundle.sha256" ] || die "$bundle and $bundle.sha256 must both be there"
say "checking the bundle"
[ "$(sha256sum < "$bundle" | cut -d' ' -f1)" = "$(cut -d' ' -f1 "$bundle.sha256")" ] || die "the bundle does not match its sha256"
need=$(tar -xzOf "$bundle" --occurrence=1 ./SIZE_MB) || die "this is not a CVE data bundle"
[[ "$need" =~ ^[0-9]{1,6}$ ]] || die "the bundle has no valid size"      # bash would run code in an unchecked number
rm -rf "$ROOT"/releases/.incoming-*                                # left by a run that was killed
free=$(df -Pm "$ROOT" | awk 'NR==2 {print $4}')
[ "$free" -gt $((need + KEEP_FREE_MB)) ] || die "needs $((need + KEEP_FREE_MB)) MB free in $ROOT, there are $free"

new="$(mktemp -d "$ROOT/releases/.incoming-XXXXXX")"; trap 'rm -rf "$new"' EXIT
say "unpacking $need MB"
tar -xzf "$bundle" -C "$new" --no-same-owner --no-same-permissions || die "the bundle cannot be unpacked"
[ -z "$(find "$new" ! -type f ! -type d)" ] || die "the bundle holds something other than files"
(cd "$new" && sha256sum --quiet --strict -c SHA256SUMS) || die "a file does not match its sha256"
[ "$(cd "$new" && find . -type f ! -name SHA256SUMS | sort)" = "$(cut -c67- "$new/SHA256SUMS" | sort)" ] || die "the file list does not match"
chmod -R u=rwX,go=rX "$new"

say "trying it with the installed scan tools: an old openssl must have known vulnerabilities"
finds() {   # finds <tool> <docker arguments>
  local tool="$1" out; shift
  out="$(docker run --rm --network none --memory 1536m --memory-swap 1536m --entrypoint sh "$@" 2>&1)" || true
  grep -qE '"(id|VulnerabilityID)": ?"CVE-' <<< "$out" || { tail -c 600 <<< "$out" >&2; die "the installed $tool finds nothing with this data"; }
}
finds grype -v "$new/grype:/opt/grype-cache:ro" ava-repo-scan:latest -c \
  'echo "{\"bomFormat\":\"CycloneDX\",\"specVersion\":\"1.5\",\"version\":1,\"components\":[{\"type\":\"library\",\"name\":\"openssl\",\"version\":\"3.0.2-0ubuntu1\",\"purl\":\"pkg:deb/ubuntu/openssl@3.0.2-0ubuntu1?distro=ubuntu-22.04\"}]}" > /tmp/s.json
   grype sbom:/tmp/s.json -o json'
finds trivy -v "$new/trivy/db:/opt/trivy-cache/db:ro" -v "$new/trivy/java-db:/opt/trivy-cache/java-db:ro" ava-linux-scan:latest -c \
  'mkdir -p /tmp/r/etc /tmp/r/var/lib/dpkg
   printf "DISTRIB_ID=Ubuntu\nDISTRIB_RELEASE=22.04\n" > /tmp/r/etc/lsb-release
   printf "Package: openssl\nStatus: install ok installed\nArchitecture: amd64\nVersion: 3.0.2-0ubuntu1\n\n" > /tmp/r/var/lib/dpkg/status
   trivy --cache-dir /opt/trivy-cache rootfs --scanners vuln --skip-db-update --skip-java-db-update --offline-scan -q -f json /tmp/r'

name="$(cat "$new/VERSION")"; old="$(name_of current)"
[[ "$name" =~ ^[0-9A-Za-z][0-9A-Za-z.-]*$ ]] || die "the bundle has no valid version"
keep="$old"
if [ "${old%_repaired}" = "$name" ]; then                          # the same version: repair it when it is damaged
  if cmp -s "$new/SHA256SUMS" "$ROOT/current/SHA256SUMS" && (cd "$ROOT/current/" && sha256sum --quiet --strict -c SHA256SUMS); then
    say "$name is already installed and undamaged"; exit 0
  fi
  say "the installed $name is damaged, replacing it"
  [ "$old" != "$name" ] || name="${name}_repaired"                 # its own folder, so that `current` always points at one
  keep="$(name_of previous)"                                       # never go back to the damaged one
fi
rm -rf "$ROOT/releases/$name"; mv "$new" "$ROOT/releases/$name"
[ -z "$keep" ] || point previous "$keep"
point current "$name"
for d in "$ROOT"/releases/*/; do                                   # keep the live version and one to go back to
  d="$(basename "$d")"; [ "$d" = "$name" ] || [ "$d" = "$keep" ] || rm -rf "$ROOT/releases/$d"
done
say "switched"; status
