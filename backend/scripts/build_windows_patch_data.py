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
_OS = re.compile(r"^Windows (7|8\.1|10|11|Server)\b", re.I)
_BUILD = re.compile(r"\b(?:10\.0\.(\d{5})|6\.[0-3]\.(\d{4}))\.(\d+)\b")
_OLD = re.compile(r"^Windows (7|8\.1|Server (2008|2012))\b", re.I)      # serviced by Monthly Rollups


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


def _product(products: dict, key: str, month: str) -> dict:
    p = products.setdefault(key, {"last": month, "hotpatch_kbs": set(), "cves": {}, "rollups": {}, "fixes": {}})
    p["last"] = max(p["last"], month)
    return p


def add_release(doc: dict, month: str, products: dict, cves: dict, unnumbered: dict) -> None:
    """Fold one monthly document into the table. unnumbered: {product name: rollup KBs listed without a build}."""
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
            rollup = "Monthly Rollup" in (r.get("SubType") or "")
            for pid in r.get("ProductID") or []:
                name = names.get(pid, "")
                if not kb or not _OS.match(name) or re.search("ARM64|32-bit|Itanium", name):
                    continue
                if rollup and not r.get("FixedBuild") and _OLD.match(name):
                    unnumbered.setdefault(name, set()).add(kb)
                for modern, older, rev in _BUILD.findall(r.get("FixedBuild") or ""):
                    p = _product(products, ("S" if "Server" in name else "C") + (modern or older), month)
                    old = p["cves"].get(cve) or [None, "", None, ""]
                    rev = int(rev)
                    if older:
                        p["fixes"].setdefault(cve, {})[kb] = rev
                        p.setdefault("names", set()).add(name)
                        if rollup:
                            p["rollups"][kb] = rev
                    elif hot:
                        p["hotpatch_kbs"].add(kb)
                        old[2] = rev if old[2] is None else min(old[2], rev)
                    elif old[0] is None or rev < old[0]:
                        old[0], old[1] = rev, kb
                    old[3] = sev.get(pid) or old[3]
                    p["cves"][cve] = old
                    title = (v.get("Title") or {}).get("Value") or "Windows vulnerability"
                    cves[cve] = [title, int(exploited or (cves.get(cve) or [0, 0])[1])]


def _finish_rollups(p: dict, unnumbered: dict) -> dict:
    """Server 2008-2012 R2: {kb: revision} of every Monthly Rollup, and per CVE [revision of the first rollup that
    has it, that rollup, the other KBs that fix it, severity]. Microsoft lists a few fixes without a rollup (the
    out-of-band WSUS update of October 2025): then that update itself, which every later rollup contains."""
    rollups = dict(p["rollups"])
    for kb in set().union(*(unnumbered.get(n, set()) for n in p["names"])) - set(rollups):
        # the CVEs of such a month have no build either, so the rollup before it stands for it
        rollups[kb] = max((r for k, r in p["rollups"].items() if int(k) < int(kb)), default=0)
        if any(r < rollups[kb] for k, r in p["rollups"].items() if int(k) > int(kb)):
            raise ValueError(f"KB{kb} has no build, and the KB numbers around it do not show its place")
    cves = {}
    for cve, fixes in p["fixes"].items():
        first = min([(r, k) for k, r in fixes.items() if k in p["rollups"]] or [(r, k) for k, r in fixes.items()])
        cves[cve] = [*first, sorted(set(fixes) - set(p["rollups"])), p["cves"][cve][3]]
    return {"last": p["last"], "hotpatch_kbs": [], "rollups": rollups, "cves": cves}


def finish(products: dict, cves: dict, newest: str, unnumbered: dict) -> dict:
    out = {}
    for key, p in sorted(products.items()):
        if p["rollups"]:
            out[key] = _finish_rollups(p, unnumbered)
            continue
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
    products, cves, unnumbered = {}, {}, {}
    for month, rid in months:          # any release that cannot be read stops the build: a gap would hide CVEs
        add_release(_get(API + "cvrf/" + rid), month, products, cves, unnumbered)
        print(month, flush=True)
    data = finish(products, cves, months[-1][0], unnumbered)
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
