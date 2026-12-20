"""The SCAP content file a host is checked with.

Red Hat's content opens with a condition on the whole benchmark ("only if redhat-release is installed"). Systems built
from Red Hat's packages use this same content for their CIS benchmark, but most of them fail that condition and every
rule came back "not applicable". Those get a copy without it. Conditions of single rules stay, the stored file is never
changed, and every other host gets the stored file itself.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import tempfile
import threading
from typing import Dict, Optional, Tuple

# Where a real oscap run gave only "not applicable". Oracle 8 and 10 and Alma 9 pass the condition: not listed.
_NEEDS_COPY = {"rockylinux": ("8", "9", "10"), "almalinux": ("8", "10"), "centos": ("9",), "oraclelinux": ("9",)}
_REBUILD_RE = re.compile(r"(rockylinux|centos|almalinux|oraclelinux)-(\d+)")
_FILE_RE = re.compile(r"ssg-(?:rhel|almalinux)(\d+)-ds\.xml")
_PLATFORM_RE = re.compile(rb'[ \t]*<xccdf-1\.2:platform idref="cpe:/o:[^"]*"/>\r?\n?')
_FIRST_ITEM_RE = re.compile(rb"<xccdf-1\.2:(?:Profile|Value|Group|Rule)\b")
# Looks for Red Hat's own signing key, which these two never have; CentOS' and Oracle's keys are known to the rule.
_KEY_RULE = b'id="xccdf_org.ssgproject.content_rule_ensure_redhat_gpgkey_installed"'
_WITHOUT_KNOWN_KEY = ("rockylinux", "almalinux")

_COPIES: Dict[Tuple[str, int, int, bool], str] = {}
_LOCK = threading.Lock()


def for_rebuild(content: bytes, keep_key_rule_off: bool) -> bytes:
    """`content` without the condition on the whole benchmark; `keep_key_rule_off` moves it onto the Red Hat key rule."""
    start = content.find(b"<xccdf-1.2:Benchmark")
    first_item = _FIRST_ITEM_RE.search(content, max(start, 0))
    if start < 0 or not first_item:
        return content
    head, body = content[start:first_item.start()], content[first_item.start():]
    platforms = b"".join(_PLATFORM_RE.findall(head))
    if not platforms:
        return content
    if keep_key_rule_off and (rule := body.find(_KEY_RULE)) >= 0:
        end = body.find(b"</xccdf-1.2:Rule>", rule)
        at = body.rfind(b"</xccdf-1.2:rationale>", rule, end)
        if at >= 0:
            at += len(b"</xccdf-1.2:rationale>")
            body = body[:at] + b"\n" + platforms.rstrip() + body[at:]
    return content[:start] + _PLATFORM_RE.sub(b"", head) + body


def path_for_host(datastream: str, os_normalized: Optional[str]) -> str:
    """The file to check this host with: `datastream` itself, or its copy for a rebuild of the same major version."""
    host = _REBUILD_RE.match((os_normalized or "").strip().lower())
    name = os.path.basename(datastream or "")
    file = _FILE_RE.fullmatch(name)
    if not host or host.group(2) not in _NEEDS_COPY[host.group(1)] or not file or host.group(2) != file.group(1) \
            or not os.path.isfile(datastream):
        return datastream
    stat = os.stat(datastream)
    key = (datastream, stat.st_mtime_ns, stat.st_size, host.group(1) in _WITHOUT_KNOWN_KEY)
    with _LOCK:
        if key not in _COPIES or not os.path.isfile(_COPIES[key]):
            with open(datastream, "rb") as src:
                content = for_rebuild(src.read(), key[3])
            folder = tempfile.mkdtemp(prefix="caiva-scap-")     # private to this user; one copy per process
            atexit.register(shutil.rmtree, folder, ignore_errors=True)
            path = os.path.join(folder, name)
            with open(path, "wb") as dst:
                dst.write(content)
            _COPIES[key] = path
        return _COPIES[key]
