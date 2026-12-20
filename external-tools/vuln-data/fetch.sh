#!/usr/bin/env bash
# Build a CVE data bundle for refresh.sh. Needs internet, docker and the images ava-repo-scan + ava-linux-scan.
#   fetch.sh <empty work folder> [windows_fixed_builds.json.gz]
# Result: ava-vulndata-<date>.tar.gz and its .sha256 in the work folder. The second argument (Microsoft's patch table,
# see backend/scripts/build_windows_patch_data.py) is optional; the bundle is complete without it.
set -euo pipefail
work="$(cd "${1:?work folder}" && pwd)"; windows="${2:-}"
[ -z "$windows" ] || gzip -t "$windows"
d="$work/data"; [ ! -e "$d" ] || { echo "$d exists already" >&2; exit 1; }
mkdir -p "$d/trivy" "$d/grype"
docker run --rm -v "$d/trivy:/out" --entrypoint sh ava-linux-scan:latest -c \
  'trivy image --download-db-only --cache-dir /out --no-progress && trivy image --download-java-db-only --cache-dir /out --no-progress'
docker run --rm -e GRYPE_DB_CACHE_DIR=/out -e GRYPE_DB_AUTO_UPDATE=true -v "$d/grype:/out" --entrypoint grype \
  ava-repo-scan:latest db update
docker run --rm -e GRYPE_DB_CACHE_DIR=/out -v "$d/grype:/out:ro" --entrypoint grype ava-repo-scan:latest db status -o json \
  > "$work/grype-status.json"
curl -fsSL --retry 3 -o "$d/kev.json" https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json
curl -fsSL --retry 3 -o "$d/epss_scores.csv.gz" https://epss.empiricalsecurity.com/epss_scores-current.csv.gz
cp "$(dirname "$0")/LICENCES.txt" "$d/"
[ -z "$windows" ] || cp "$windows" "$d/windows_fixed_builds.json.gz"
python3 - "$d" "$work/grype-status.json" <<'PY'
import datetime, gzip, hashlib, json, os, sys
root, status = sys.argv[1], json.load(open(sys.argv[2]))
meta = lambda name: json.load(open(f"{root}/trivy/{name}/metadata.json"))
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()
assert len(json.load(open(f"{root}/kev.json"))["vulnerabilities"]) > 1000, "kev.json is not the KEV list"
assert b"\ncve,epss,percentile" in gzip.open(f"{root}/epss_scores.csv.gz").read(300), "not the EPSS file"
databases = {"grype": {"schema": int(status["schemaVersion"].lstrip("v").split(".")[0]), "built": status["built"]},
             **{f"trivy/{n}": {"schema": meta(n)["Version"], "built": meta(n)["UpdatedAt"]} for n in ("db", "java-db")}}
names = sorted(os.path.relpath(os.path.join(p, f), root) for p, _, fs in os.walk(root) for f in fs)
files = {n: {"size": os.path.getsize(f"{root}/{n}"), "sha256": sha(f"{root}/{n}")} for n in names}
version = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d-%H%M")
write = lambda name, text: open(f"{root}/{name}", "w", newline="\n").write(text)
# one database per line: refresh.sh --status reads the dates without python
write("manifest.json", '{"version": "%s",\n"databases": {\n%s},\n"files": %s}\n' % (
    version, ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in databases.items()), json.dumps(files, indent=0)))
write("VERSION", version + "\n")
write("SIZE_MB", f"{sum(f['size'] for f in files.values()) // 1048576 + 1}\n")
write("SHA256SUMS", "".join(f"{sha(f'{root}/{n}')}  ./{n}\n" for n in names + ["SIZE_MB", "VERSION", "manifest.json"]))
PY
out="ava-vulndata-$(cat "$d/VERSION").tar.gz"; cd "$work"
zip="$(command -v pigz || command -v gzip)"
tar -C "$d" --owner=0 --group=0 -cf - ./SIZE_MB ./VERSION ./manifest.json ./SHA256SUMS ./LICENCES.txt ./kev.json \
  ./epss_scores.csv.gz ./grype ./trivy   $([ -z "$windows" ] || echo ./windows_fixed_builds.json.gz) | "$zip" > "$out"
sha256sum "$out" > "$out.sha256"
ls -la "$out"; cat "$d/manifest.json" | head -6
