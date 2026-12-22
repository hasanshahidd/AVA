"""CAIVA API lane: summarise a CATS report folder into JSON lines, keeping only what CAIVA stores.

    python3 /work/ava_cats_summary.py /tmp/cats-report

Request headers and bodies (which carry the login) never leave the container: only the fuzzer, scenario,
result and reason, the path, the method, the URL and the response code are printed, for error/warn results.
"""
from __future__ import annotations

import glob
import json
import os
import sys

KEEP = ("result", "resultReason", "resultDetails", "fuzzer", "scenario", "contractPath", "fullRequestPath",
        "expectedResult")
SKIP_FILES = ("cats-summary-report.json", "execution_times.json")
MAX_FILES = 5000


def summarise(report_dir: str):
    files = [f for f in glob.glob(os.path.join(report_dir, "**", "*.json"), recursive=True)
             if os.path.basename(f) not in SKIP_FILES]
    for f in sorted(files)[:MAX_FILES]:
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not d.get("fuzzer") or \
                str(d.get("result") or "").lower() not in ("error", "warn", "warning"):
            continue
        req = d.get("request") if isinstance(d.get("request"), dict) else {}
        resp = d.get("response") if isinstance(d.get("response"), dict) else {}
        out = {k: d[k] for k in KEEP if d.get(k) is not None}
        out.update(httpMethod=req.get("httpMethod") or d.get("httpMethod"), url=req.get("url"),
                   responseCode=resp.get("responseCode"))
        yield out


if __name__ == "__main__":
    for row in summarise(sys.argv[1] if len(sys.argv) > 1 else "/tmp/cats-report"):
        print(json.dumps(row))
