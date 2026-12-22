"""Mobile app file (APK / IPA): static read of the package for the API base URLs, hosts and paths it calls.
No execution, no emulator, nothing written to disk: the zip is read in memory, entry by entry, with
size / count / ratio caps (zip bomb) and a refusal of any entry name with '..' or an absolute path (zip slip).
Strings come from dex files, resources.arsc, binary XML, assets (React Native / Cordova / Flutter bundles),
config files and, in an IPA, the app binary. Hard-coded secrets are reported as kind + file only."""
from __future__ import annotations

import io
import posixpath
import re
import zipfile

MAX_APP_BYTES = 200 * 1024 * 1024
MAX_ENTRIES = 20_000
MAX_ENTRY_BYTES = 50 * 1024 * 1024
MAX_TOTAL_READ = 400 * 1024 * 1024
MAX_RATIO = 200                     # uncompressed / compressed per entry; above = zip bomb

_TEXT_EXT = (".js", ".json", ".xml", ".properties", ".plist", ".config", ".conf", ".cfg", ".ini", ".yaml", ".yml",
             ".txt", ".html", ".htm", ".bundle", ".env", ".strings", ".dart", ".graphql")
_BIN_NAMES = re.compile(r"(^|/)(classes\d*\.dex|resources\.arsc|libapp\.so|[^/]+\.dex)$", re.I)
_SKIP = re.compile(r"\.(png|jpe?g|gif|webp|svg|ttf|otf|woff2?|mp3|mp4|wav|ogg|car|nib|storyboardc|ico|bin|tflite|"
                   r"zip|jar|aar|apk|ipa|so|dylib|a|o|pb|lottie|pdf|mov|der|cer|crt|p12|bks|keystore)$", re.I)


class AppFileError(ValueError):
    """The file is refused; the message is shown to the user as-is."""


def _safe_name(name: str) -> bool:
    n = name.replace("\\", "/")
    return not (n.startswith("/") or re.match(r"^[A-Za-z]:", n) or ".." in n.split("/"))


def _wanted(name: str, ipa_app_dir: str | None) -> bool:
    low = name.lower()
    if low.endswith("/") or _SKIP.search(low):
        return False
    if _BIN_NAMES.search(low) or low.endswith(_TEXT_EXT) or low.startswith("assets/") or low.startswith("res/"):
        return True
    # IPA: the app binary is the extension-less file directly inside Payload/<App>.app/
    return bool(ipa_app_dir and posixpath.dirname(name) == ipa_app_dir and "." not in posixpath.basename(name))


def open_package(data: bytes) -> tuple:
    """(zipfile, kind 'apk'|'ipa') after the guards; raises AppFileError."""
    if len(data) > MAX_APP_BYTES:
        raise AppFileError("The app file is larger than 200 MB.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise AppFileError("Not an APK or IPA (not a zip package).") from None
    infos = z.infolist()
    if len(infos) > MAX_ENTRIES:
        raise AppFileError(f"The package has more than {MAX_ENTRIES} entries.")
    for i in infos:
        if not _safe_name(i.filename):
            raise AppFileError(f"Refused: the package has an entry outside its own folder ({i.filename[:80]}).")
        if i.file_size > MAX_ENTRY_BYTES * 8 or (i.compress_size and i.file_size / i.compress_size > MAX_RATIO
                                                 and i.file_size > 1024 * 1024):
            raise AppFileError(f"Refused: {i.filename[:80]} expands too much (zip bomb guard).")
    names = {i.filename for i in infos}
    if "AndroidManifest.xml" in names or any(n.endswith(".dex") for n in names):
        return z, "apk"
    if any(n.startswith("Payload/") and ".app/" in n for n in names):
        return z, "ipa"
    raise AppFileError("Not an APK or IPA: no AndroidManifest.xml / classes.dex and no Payload/*.app.")


def _read_capped(z: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Read at most MAX_ENTRY_BYTES; stop early when the real stream expands past the ratio (a lying header)."""
    out = bytearray()
    with z.open(info) as f:
        while len(out) < MAX_ENTRY_BYTES:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            out += chunk
            if info.compress_size and len(out) > 1024 * 1024 and len(out) / info.compress_size > MAX_RATIO:
                raise AppFileError(f"Refused: {info.filename[:80]} expands too much (zip bomb guard).")
    return bytes(out[:MAX_ENTRY_BYTES])


def extract(data: bytes) -> dict:
    """{kind, found: Found, secrets: [{kind, location, count}], entries_read, bytes_read, app_id}"""
    from .extract import REL_RE, URL_RE, Found, secrets_in, strings_in
    z, kind = open_package(data)
    ipa_dir = next((m.group(0) for n in z.namelist() for m in [re.match(r"Payload/[^/]+\.app(?=/)", n)] if m),
                   None) if kind == "ipa" else None
    found, secrets, total, read = Found(), [], 0, 0
    app_id = None
    for info in z.infolist():
        if not _wanted(info.filename, ipa_dir):
            continue
        if total + min(info.file_size, MAX_ENTRY_BYTES) > MAX_TOTAL_READ:
            break
        blob = _read_capped(z, info)
        total += len(blob)
        read += 1
        secrets_in(blob.decode("latin-1"), info.filename, secrets)
        for s in strings_in(blob):
            for m in URL_RE.finditer(s):
                found.add_url(m.group(), where=info.filename)
            for m in REL_RE.finditer(s):
                found.add_path(m.group(1))
        if info.filename.endswith("Info.plist") and app_id is None:
            m = re.search(rb"CFBundleIdentifier</key>\s*<string>([^<]{1,200})</string>", blob)
            app_id = m.group(1).decode("utf-8", "ignore") if m else None
    # relative paths belong to the app's API host only when there is exactly one
    if len(found.apis) == 1:
        found.attach_relative(next(iter(found.apis)))
    return {"kind": kind, "found": found, "secrets": secrets[:200], "entries_read": read, "bytes_read": total,
            "app_id": app_id, "unattached_paths": sorted(found.relative)[:200]}

