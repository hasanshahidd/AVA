"""Static checks of model / pickle files for the repo AI scan (F15): never loads, imports or runs anything.

check_pickle: every import a pickle makes, read with pickletools.genops only (torch zip .pkl members, gzip / bz2 /
xz / zlib joblib streams), capped at 200 MB; one that cannot be parsed is "unparseable", never "clean".
model_header: safetensors / GGUF header sanity.
"""
from __future__ import annotations

import bz2
import gzip
import io
import json
import lzma
import os
import pickletools
import struct
import zipfile
import zlib
from typing import Any, Dict, List, Optional, Tuple

PICKLE_CAP = 200 * 1024 * 1024


# ─── pickles ─────────────────────────────────────────────────────────────────

# Imports a pickle can use to run code or touch the system when it is loaded. Module "*" = every name.
_DANGEROUS = {
    "os": "*", "posix": "*", "nt": "*", "subprocess": "*", "sys": "*", "socket": "*", "shutil": "*", "runpy": "*",
    "pty": "*", "commands": "*", "code": "*", "importlib": "*", "ctypes": "*", "multiprocessing": "*",
    "webbrowser": "*", "requests": "*", "urllib": "*", "urllib.request": "*", "http.client": "*", "httplib": "*",
    "marshal": "*", "pickle": "*", "_pickle": "*", "cPickle": "*", "dill": "*", "cloudpickle": "*", "asyncio": "*",
    "pydoc": {"locate", "pipepager", "tempfilepager"}, "types": {"CodeType", "FunctionType"},
    "operator": {"attrgetter", "methodcaller"}, "torch.hub": "*", "numpy.testing._private.utils": {"runstring"},
    "builtins": {"eval", "exec", "execfile", "compile", "open", "__import__", "getattr", "setattr", "delattr",
                 "apply", "input", "breakpoint", "globals", "locals", "vars"},
}
_DANGEROUS["__builtin__"] = _DANGEROUS["builtins"]


def _is_dangerous(module: str, name: str) -> bool:
    for mod in (module, module.split(".")[0]):
        rule = _DANGEROUS.get(mod)
        if rule == "*" or (isinstance(rule, set) and name in rule):
            return True
    return False


class _CapExceeded(Exception):
    pass


class _Capped(io.RawIOBase):
    """A read-only stream that stops at PICKLE_CAP bytes (decompression bombs, huge streams)."""

    def __init__(self, f):
        self._f, self._left, self._pos = f, PICKLE_CAP, 0

    def readable(self):
        return True

    def tell(self):   # genops reports opcode positions through tell(); the inner streams need not seek
        return self._pos

    def readinto(self, b):
        if self._left <= 0:
            raise _CapExceeded()
        data = self._f.read(min(len(b), self._left))
        self._left -= len(data)
        self._pos += len(data)
        b[:len(data)] = data
        return len(data)


def _globals_in(stream) -> Tuple[List[str], Optional[str]]:
    """Every global a pickle stream imports (GLOBAL, INST, STACK_GLOBAL) via pickletools.genops, plus the
    parse error if the stream is not a valid pickle. Up to 5 consecutive pickles (legacy torch.save files hold
    several); only a failure in the FIRST counts as unparseable."""
    found: List[str] = []
    buf = io.BufferedReader(_Capped(stream))
    for i in range(5):
        if i and buf.peek(1)[:1] != b"\x80":
            break
        memo: Dict[Any, Any] = {}
        strs: List[Any] = []
        try:
            for op, arg, _pos in pickletools.genops(buf):
                if op.name in ("GLOBAL", "INST"):
                    found.append(str(arg).replace(" ", ".", 1))
                elif op.name == "STACK_GLOBAL":
                    found.append(f"{strs[-2] if len(strs) > 1 else '?'}.{strs[-1] if strs else '?'}")
                elif op.name in ("SHORT_BINUNICODE", "BINUNICODE", "BINUNICODE8", "UNICODE", "SHORT_BINSTRING",
                                 "BINSTRING", "STRING"):
                    strs.append(arg)
                elif op.name == "MEMOIZE":
                    memo[len(memo)] = strs[-1] if strs else None
                elif op.name in ("PUT", "BINPUT", "LONG_BINPUT"):
                    memo[arg] = strs[-1] if strs else None
                elif op.name in ("GET", "BINGET", "LONG_BINGET") and isinstance(memo.get(arg), str):
                    strs.append(memo[arg])
        except _CapExceeded:
            raise
        except Exception as e:  # noqa: BLE001 - not a pickle / truncated / corrupt
            if i == 0:
                return found, f"{type(e).__name__}: {str(e)[:120]}"
            break
    return found, None


_LFS = b"version https://git-lfs.github.com/spec/v1"


def _open_pickles(path: str):
    """(label, stream) per pickle in the file: the .pkl members of a zip (torch, TorchScript), a gzip / bz2 /
    xz / zlib-compressed pickle (joblib), else the file itself."""
    with open(path, "rb") as f:
        head = f.read(6)
    if head[:4] == b"PK\x03\x04":
        z = zipfile.ZipFile(path)
        names = [n for n in z.namelist() if n.endswith(".pkl")][:20]
        return [(n, z.open(n)) for n in names], z
    if head[:2] == b"\x1f\x8b":
        return [("", gzip.open(path, "rb"))], None
    if head[:3] == b"BZh":
        return [("", bz2.open(path, "rb"))], None
    if head == b"\xfd7zXZ\x00":
        return [("", lzma.open(path, "rb"))], None
    if head[:1] == b"\x78" and head[1:2] in (b"\x01", b"\x5e", b"\x9c", b"\xda"):
        return [("", _ZlibReader(path))], None
    return [("", open(path, "rb"))], None


class _ZlibReader(io.RawIOBase):
    def __init__(self, path: str):
        self._f, self._d, self._buf = open(path, "rb"), zlib.decompressobj(), b""

    def readable(self):
        return True

    def readinto(self, b):
        while not self._buf:
            data = self._d.unconsumed_tail or self._f.read(65536)
            if not data:
                self._buf = self._d.flush()
                if not self._buf:
                    return 0
                break
            self._buf = self._d.decompress(data, 1 << 20)   # bounded output per call (bombs stop at the cap)
            if self._d.eof and not self._buf:
                return 0
        n = min(len(b), len(self._buf))
        b[:n], self._buf = self._buf[:n], self._buf[n:]
        return n

    def close(self):
        self._f.close()
        super().close()


def check_pickle(path: str) -> Dict[str, Any]:
    """Static check of one pickle-bearing file. status: dangerous | clean | unparseable | too_large | lfs |
    not_pickle. Never loads the pickle. `dangerous` lists the risky imports, `globals` every import seen."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(len(_LFS))
        if head == _LFS:
            return {"status": "lfs", "globals": [], "dangerous": [], "detail": "Git LFS pointer; content not in the checkout"}
        if head[:4] != b"PK\x03\x04" and size > PICKLE_CAP:
            return {"status": "too_large", "globals": [], "dangerous": [], "detail": f"{size} bytes, over the 200 MB cap"}
        if os.path.splitext(path)[1].lower() == ".bin" and head[:1] != b"\x80" and head[:4] != b"PK\x03\x04":
            return {"status": "not_pickle", "globals": [], "dangerous": [], "detail": ""}
        streams, z = _open_pickles(path)
    except (OSError, zipfile.BadZipFile) as e:
        return {"status": "unparseable", "globals": [], "dangerous": [], "detail": f"{type(e).__name__}: {str(e)[:120]}"}
    if z is not None and not streams:
        z.close()
        return {"status": "not_pickle", "globals": [], "dangerous": [], "detail": "zip without a .pkl member"}
    found, errors, too_large = [], [], False
    try:
        for label, s in streams:
            try:
                g, err = _globals_in(s)
                found += g
                if err:
                    errors.append(f"{label + ': ' if label else ''}{err}")
            except _CapExceeded:
                too_large = True
            except (OSError, EOFError, zlib.error, lzma.LZMAError, zipfile.BadZipFile) as e:
                errors.append(f"{label + ': ' if label else ''}{type(e).__name__}")
            finally:
                s.close()
    finally:
        if z is not None:
            z.close()
    seen = list(dict.fromkeys(found))
    bad = [g for g in seen if _is_dangerous(*g.rsplit(".", 1))] if seen else []
    if bad:
        return {"status": "dangerous", "globals": seen, "dangerous": bad, "detail": ""}
    if errors:
        return {"status": "unparseable", "globals": seen, "dangerous": [], "detail": "; ".join(errors)[:300]}
    if too_large:
        return {"status": "too_large", "globals": seen, "dangerous": [], "detail": "pickle stream over the 200 MB cap"}
    return {"status": "clean", "globals": seen, "dangerous": [], "detail": ""}


# ─── model files ─────────────────────────────────────────────────────────────

def model_header(path: str, size: int) -> str:
    """Header sanity of a safetensors / GGUF file: "valid", "invalid: <why>", "lfs pointer" or "" (no check)."""
    ext = os.path.splitext(path)[1].lower()
    try:
        with open(path, "rb") as f:
            head = f.read(len(_LFS))
            if head == _LFS:
                return "Git LFS pointer (weights not in the checkout)"
            if ext == ".gguf":
                ok = head[:4] == b"GGUF" and struct.unpack("<I", head[4:8])[0] in (1, 2, 3)
                return "valid" if ok else "invalid: no GGUF magic / version"
            if ext != ".safetensors":
                return ""
            if size < 8:
                return "invalid: shorter than the 8-byte header length"
            (n,) = struct.unpack("<Q", head[:8])
            if n > min(100 * 1024 * 1024, size - 8):
                return "invalid: header length out of range"
            f.seek(8)
            hdr = json.loads(f.read(n))
        if not isinstance(hdr, dict):
            return "invalid: header is not a JSON object"
        data = size - 8 - n
        for name, t in hdr.items():
            if name == "__metadata__":
                continue
            offs = t.get("data_offsets") if isinstance(t, dict) else None
            if not (isinstance(t, dict) and isinstance(t.get("dtype"), str) and isinstance(t.get("shape"), list)
                    and isinstance(offs, list) and len(offs) == 2 and 0 <= offs[0] <= offs[1] <= data):
                return f"invalid: tensor {str(name)[:60]} has a bad dtype / shape / offsets"
        return "valid"
    except (OSError, ValueError, struct.error) as e:
        return f"invalid: {type(e).__name__}"
