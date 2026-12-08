"""OTLP/HTTP request bodies -> plain dicts in the OTLP/JSON shape (camelCase keys, hex trace and span ids).

Protobuf (application/x-protobuf) needs the ``opentelemetry-proto`` package, imported lazily: without it a
protobuf body is refused with 415 and JSON keeps working. gzip bodies are inflated with a running size cap.
"""
from __future__ import annotations

import base64
import binascii
import json
import zlib
from typing import Any, Dict, List, Optional

MAX_BODY_BYTES = 10 * 1024 * 1024        # compressed and inflated
MAX_ATTR_DEPTH = 8                        # nested array / kvlist attribute values
KINDS = ("traces", "logs", "metrics")
_ID_FIELDS = {"traceId", "spanId", "parentSpanId"}


class OtlpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def inflate(body: bytes, encoding: Optional[str]) -> bytes:
    enc = (encoding or "").strip().lower()
    if enc in ("", "identity"):
        return body
    if enc not in ("gzip", "deflate"):
        raise OtlpError(415, f"Content-Encoding {enc!r} is not supported (send gzip or none).")
    d = zlib.decompressobj(16 + zlib.MAX_WBITS if enc == "gzip" else zlib.MAX_WBITS)
    try:
        out = d.decompress(body, MAX_BODY_BYTES + 1)
    except zlib.error:
        raise OtlpError(400, "The body is not valid gzip.")
    if len(out) > MAX_BODY_BYTES or d.unconsumed_tail:
        raise OtlpError(413, "The inflated body is larger than 10 MB.")
    return out


def _proto_class(kind: str):
    try:
        if kind == "traces":
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest as C
        elif kind == "logs":
            from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest as C
        else:
            from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest as C
    except ImportError:
        raise OtlpError(415, "This server cannot read OTLP protobuf yet; set OTEL_EXPORTER_OTLP_PROTOCOL=http/json.")
    return C


def _hex_ids(v: Any) -> Any:
    """MessageToDict writes bytes as base64; OTLP/JSON ids are hex."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k in _ID_FIELDS and isinstance(x, str):
                try:
                    x = base64.b64decode(x).hex()
                except (binascii.Error, ValueError):
                    x = ""
            out[k] = _hex_ids(x)
        return out
    if isinstance(v, list):
        return [_hex_ids(x) for x in v]
    return v


def decode(kind: str, content_type: Optional[str], body: bytes) -> Dict[str, Any]:
    ctype = (content_type or "").split(";")[0].strip().lower()
    try:
        if ctype == "application/x-protobuf":
            from google.protobuf.json_format import MessageToDict
            from google.protobuf.message import DecodeError
            cls = _proto_class(kind)
            try:
                msg = cls.FromString(body)
            except DecodeError:
                raise OtlpError(400, "The body is not a valid OTLP protobuf message.")
            return _hex_ids(MessageToDict(msg))
        if ctype in ("application/json", ""):
            try:
                data = json.loads(body or b"{}")
            except (ValueError, UnicodeDecodeError):
                raise OtlpError(400, "The body is not valid JSON.")
            if not isinstance(data, dict):
                raise OtlpError(400, "The body must be an OTLP JSON object.")
            return data
    except RecursionError:
        raise OtlpError(400, "The body is nested too deeply.")
    raise OtlpError(415, "Send application/x-protobuf or application/json.")


# ─── value helpers (both shapes: JSON ints may be strings, enums ints or names) ─

MAX_VALUES = 2048                         # decoded values per attribute set, nested ones included
MAX_ITEMS = 256                           # keys of one attribute set / items of one array


def attr_value(v: Any, depth: int = 0, left: Optional[List[int]] = None) -> Any:
    left = left if left is not None else [MAX_VALUES]
    if not isinstance(v, dict) or depth > MAX_ATTR_DEPTH or left[0] <= 0:
        return None
    left[0] -= 1
    if "stringValue" in v:
        return v["stringValue"]
    if "boolValue" in v:
        return bool(v["boolValue"])
    if "intValue" in v:
        try:
            return int(v["intValue"])
        except (TypeError, ValueError):
            return None
    if "doubleValue" in v:
        try:
            return float(v["doubleValue"])
        except (TypeError, ValueError):
            return None
    if "arrayValue" in v:
        values = (v["arrayValue"] or {}).get("values") if isinstance(v["arrayValue"], dict) else None
        return [attr_value(x, depth + 1, left) for x in values[:MAX_ITEMS]] if isinstance(values, list) else []
    if "kvlistValue" in v:
        kv = v["kvlistValue"]
        return attrs(kv.get("values") if isinstance(kv, dict) else None, depth + 1, left)
    return None


def attrs(items: Any, depth: int = 0, left: Optional[List[int]] = None) -> Dict[str, Any]:
    """OTLP key/value list -> dict; at most MAX_ITEMS keys per level and MAX_VALUES values in all (nested too)."""
    left = left if left is not None else [MAX_VALUES]
    out: Dict[str, Any] = {}
    for a in items[:MAX_ITEMS] if isinstance(items, list) else []:
        if left[0] <= 0:
            break
        if isinstance(a, dict) and isinstance(a.get("key"), str):
            out[a["key"][:200]] = attr_value(a.get("value"), depth, left)
    return out


def nanos(v: Any) -> Optional[int]:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def is_error_status(status: Any) -> bool:
    code = (status or {}).get("code") if isinstance(status, dict) else None
    return code in (2, "2", "STATUS_CODE_ERROR")


def is_cumulative(temporality: Any) -> bool:
    return temporality in (2, "2", "AGGREGATION_TEMPORALITY_CUMULATIVE")
