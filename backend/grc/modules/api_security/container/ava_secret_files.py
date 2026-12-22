"""CAIVA API lane: write a tool's login file in the scan container's /tmp (mode 600) from $AVA_API_TOKEN.

    python3 /work/ava_secret_files.py cats|ffuf <base_url> <header name> <value prefix>

The arguments carry no secret; the token is read from the environment, so it is in no argv and never on the
host disk. A token with a line break is refused for the raw-HTTP ffuf request (it would inject headers).
"""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import urlsplit

CATS_HEADERS = "/tmp/cats-headers.yml"
FFUF_REQUEST = "/tmp/ffuf-req.txt"


def cats_headers(header: str, prefix: str, token: str) -> str:
    """CATS --headers file (JSON is YAML): the login on every path."""
    return json.dumps({"all": {header: prefix + token} if token else {}})


def ffuf_request(base_url: str, header: str, prefix: str, token: str) -> str:
    """Raw GET request for ffuf -request, FUZZ after the base path."""
    sp = urlsplit(base_url)
    lines = [f"GET {sp.path.rstrip('/')}/FUZZ HTTP/1.1", f"Host: {sp.netloc}", "User-Agent: caiva-api-discovery",
             "Accept: */*"]
    if token:
        if "\r" in token or "\n" in token:
            raise ValueError("token has a line break")
        lines.append(f"{header}: {prefix}{token}")
    return "\r\n".join(lines) + "\r\n\r\n"


def main(argv: list) -> int:
    kind, base_url, header, prefix = (argv + ["", "", "Authorization", ""])[:4]
    token = os.environ.get("AVA_API_TOKEN", "")
    os.umask(0o077)
    if kind not in ("cats", "ffuf"):
        return 2
    path = CATS_HEADERS if kind == "cats" else FFUF_REQUEST
    try:
        body = cats_headers(header, prefix, token) if kind == "cats" else ffuf_request(base_url, header, prefix, token)
    except ValueError as e:
        print(f"ava_secret_files: {e}; running without the login", file=sys.stderr)
        body = ffuf_request(base_url, header, prefix, "")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
