"""How every API source (spec upload, probe, discovery sources, code, gateway and other connectors) merges into one
API asset: the base-URL key (same key = same asset) and the found-by labels. No imports from the app, so the
connectors can use it without the catalogue."""
from urllib.parse import urlsplit


def normalise_base_url(url: str) -> str:
    """Scheme + host lower-cased, default port dropped, no trailing slash, no query; "" when not a URL.
    https://API.bank.test:443/v2/ == https://api.bank.test/v2"""
    sp = urlsplit((url or "").strip())
    scheme, host = (sp.scheme or "").lower(), (sp.hostname or "").lower()
    if not scheme or not host:
        return ""
    try:
        port = sp.port
    except ValueError:      # a port that is not a number
        return ""
    port = "" if port in (None, {"http": 80, "https": 443}.get(scheme)) else f":{port}"
    return f"{scheme}://{host}{port}{sp.path.rstrip('/')}"


def found_by_labels(sources: dict) -> list:
    """platform_properties.found_by from platform_properties.sources: each source's label, sorted, once."""
    return sorted({str(s.get("label") or key) for key, s in (sources or {}).items()})
