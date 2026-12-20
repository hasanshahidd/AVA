"""Build the Windows patch table that grc/modules/pentest/win_patch.py reads. Run after each monthly release:

    python scripts/build_windows_patch_data.py [data/windows_fixed_builds.json.gz]

Needs internet (Microsoft's public MSRC API, no key), about 6 minutes. An offline server gets the finished file:
copy it to backend/data/ (or set AVA_WIN_PATCH_DATA); no restart needed. The output is Microsoft's data and is
git-ignored on purpose: whether it may be redistributed is an open question, so do not commit it.
"""
import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

API = "https://api.msrc.microsoft.com/cvrf/v3.0/"
FIRST = "2020-12"        # the first release that carries FixedBuild
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_OS = re.compile(r"^Windows (10|11|Server)\b", re.I)
_BUILD = re.compile(r"\b10\.0\.(\d{5})\.(\d+)\b")


def _get(url: str) -> dict:
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.load(r)
        except (OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def release_month(rid: str) -> "str | None":
    m = re.fullmatch(r"(\d{4})-([A-Z][a-z]{2})", rid)
    return f"{m.group(1)}-{_MONTHS.index(m.group(2)) + 1:02d}" if m and m.group(2) in _MONTHS else None


def add_release(doc: dict, month: str, products: dict, cves: dict) -> None:
    """Fold one monthly document into the table."""
    names = {p["ProductID"]: p["Value"] for p in doc["ProductTree"]["FullProductName"]}
    for v in doc.get("Vulnerability") or []:
        cve = str(v.get("CVE") or "")
        if not cve.startswith("CVE-"):
            continue
        sev = {p: (t.get("Description") or {}).get("Value") or "" for t in v.get("Threats") or []
               if t.get("Type") == 3 for p in t.get("ProductID") or []}
        exploited = any(t.get("Type") == 1 and "Exploited:Yes" in ((t.get("Description") or {}).get("Value") or "")
                        for t in v.get("Threats") or [])
        for r in v.get("Remediations") or []:
            kb = re.sub(r"\D", "", (r.get("Description") or {}).get("Value") or "")
            hot = "hotpatch" in (r.get("SubType") or "").lower()
            for pid in r.get("ProductID") or []:
                name = names.get(pid, "")
                if not kb or not _OS.match(name) or "ARM64" in name or "32-bit" in name:
                    continue
                for build, rev in _BUILD.findall(r.get("FixedBuild") or ""):
                    p = products.setdefault(("S" if "Server" in name else "C") + build,
                                            {"last": month, "hotpatch_kbs": set(), "cves": {}})
                    p["last"] = max(p["last"], month)
                    old = p["cves"].get(cve) or [None, "", None, ""]
                    rev = int(rev)
                    if hot:
                        p["hotpatch_kbs"].add(kb)
                        old[2] = rev if old[2] is None else min(old[2], rev)
                    elif old[0] is None or rev < old[0]:
                        old[0], old[1] = rev, kb
                    old[3] = sev.get(pid) or old[3]
                    p["cves"][cve] = old
                    title = (v.get("Title") or {}).get("Value") or "Windows vulnerability"
                    cves[cve] = [title, int(exploited or (cves.get(cve) or [0, 0])[1])]


def finish(products: dict, cves: dict, newest: str) -> dict:
    out = {}
    for key, p in sorted(products.items()):
        # a CVE listed only as a hotpatch has no ordinary update to compare with
        good = {c: e for c, e in p["cves"].items() if e[0] is not None}
        if good:
            out[key] = {"last": p["last"], "hotpatch_kbs": sorted(p["hotpatch_kbs"]), "cves": good}
    used = {c for p in out.values() for c in p["cves"]}
    return {"built": date.today().isoformat(), "newest_release": newest, "products": out,
            "cves": {c: cves[c] for c in sorted(used)}}


def main(dest: Path) -> None:
    months = sorted({(m, u["ID"]) for u in _get(API + "updates")["value"]
                     if (m := release_month(u["ID"])) and m >= FIRST})
    products, cves = {}, {}
    for month, rid in months:          # any release that cannot be read stops the build: a gap would hide CVEs
        add_release(_get(API + "cvrf/" + rid), month, products, cves)
        print(month, flush=True)
    data = finish(products, cves, months[-1][0])
    blob = gzip.compress(json.dumps(data, separators=(",", ":")).encode("utf-8"), mtime=0)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, dest)
    print(f"{dest}: {len(data['products'])} products, {len(data['cves'])} CVEs, {len(blob)} bytes, "
          f"sha256 {hashlib.sha256(blob).hexdigest()}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1
         else Path(__file__).resolve().parents[1] / "data" / "windows_fixed_builds.json.gz")
