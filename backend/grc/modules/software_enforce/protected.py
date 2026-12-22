"""Software CAIVA never acts on. Checked here before anything is sent, and again on the PC by the agent.

Built in (cannot be switched off): the operating system, drivers and shared runtimes, the CAIVA / ComplyVerse agent,
and security tools (EDR and antivirus, as security_classifier names them). Seeded and editable by the admin (tenant
setting "software_protected"): the remote-access, VPN, backup and monitoring families, plus their own list of exact
names (optionally with the publisher).
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional

SETTING = "software_protected"
EDITABLE_CATEGORIES = {"remote_access": "remote access", "vpn": "VPN", "backup": "backup", "monitoring": "monitoring"}
DEFAULT = {"categories": sorted(EDITABLE_CATEGORIES), "items": [], "uninstall": False}
BUILTIN = ["The operating system, drivers and shared runtimes", "The CAIVA / ComplyVerse agent",
           "Security tools (EDR and antivirus)"]
MAX_ITEMS = 500

_SECURITY = {"edr": "a security (EDR) tool", "antivirus": "an antivirus"}
_OS_NAME = re.compile(
    r"\b(drivers?|chipset|firmware|bios|uefi|redistributable|runtime|\.net( framework| desktop runtime| core)?|"
    r"visual c\+\+|directx|webview2|windows (sdk|update|defender|security|subsystem|driver|app runtime)|"
    r"kernel|linux-(image|headers|firmware|modules)\S*|glibc|libc6|systemd|grub2?|openssh\S*|sudo|coreutils|"
    r"util-linux|bash|dpkg|rpm|apt|dnf|yum|pam|selinux\S*|polkit\S*|dbus\S*|udev|xorg\S*|mesa\S*|"
    r"cron\S*|rsyslog\S*|syslog-ng|auditd?|network-?manager\S*|firewalld|ufw|chrony\S*|ntp\S*|iptables\S*|"
    r"nftables|apparmor\S*|cloud-init|snapd|cups\S*|avahi\S*|logrotate|openssl|ca-certificates)\b", re.I)
_OS_PUBLISHER = re.compile(r"^microsoft windows$", re.I)
_MS_OS_NAME = re.compile(r"^(microsoft )?windows\b|^microsoft (update|update health)", re.I)
_AGENT = re.compile(r"caiva|complyverse|\bava[ -]?agent\b|avaagent", re.I)
_SYSTEM_DIR = re.compile(r"^\\\\|^[a-z]:\\windows(\\|$)|\\common files(\\|$)|\\program files( \(x86\))?\\windows[^\\]*(\\|$)|"
                         r"\\windowsapps(\\|$)|^/(system|bin|sbin|lib|lib64|usr/lib/systemd|"
                         r"usr/sbin|usr/libexec|boot|etc)(/|$)|^/library/apple(/|$)", re.I)


def norm(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def settings_of(tenant_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The tenant's editable part (the default until the admin saves one)."""
    v = (tenant_settings or {}).get(SETTING)
    if not isinstance(v, dict):
        return {"categories": list(DEFAULT["categories"]), "items": [], "uninstall": False}
    cats = [c for c in v.get("categories") or [] if c in EDITABLE_CATEGORIES]
    items = [{"name": str(i.get("name") or "").strip()[:255], "publisher": str(i.get("publisher") or "").strip()[:255]}
             for i in v.get("items") or [] if isinstance(i, dict) and str(i.get("name") or "").strip()]
    # uninstall on PCs: off until the admin turns it on (it cannot be undone)
    return {"categories": sorted(set(cats)), "items": items[:MAX_ITEMS], "uninstall": v.get("uninstall") is True}


def clean_settings(body: Dict[str, Any]) -> Dict[str, Any]:
    """What the admin saves: known categories only, names required (raises ValueError otherwise)."""
    cats = body.get("categories") or []
    bad = [c for c in cats if c not in EDITABLE_CATEGORIES]
    if bad:
        raise ValueError(f"unknown categories: {', '.join(map(str, bad))}")
    items = body.get("items") or []
    if len(items) > MAX_ITEMS:
        raise ValueError(f"At most {MAX_ITEMS} protected names.")
    if any(not isinstance(i, dict) or not str(i.get("name") or "").strip() for i in items):
        raise ValueError("Every protected entry needs a name.")
    return settings_of({SETTING: {"categories": cats, "items": items, "uninstall": body.get("uninstall") is True}})


def why_protected(name: str, publisher: Optional[str], locations: Iterable[str],
                  tenant_settings: Optional[Dict[str, Any]]) -> Optional[str]:
    """Why CAIVA never acts on this software, or None."""
    from grc.modules.compliance_plugins.services.security_classifier import classify
    n, p = norm(name), norm(publisher)
    if _AGENT.search(n) or _AGENT.search(p):
        return "Protected: the CAIVA / ComplyVerse agent."
    if _OS_NAME.search(n) or _OS_PUBLISHER.match(p) or (p.startswith("microsoft") and _MS_OS_NAME.match(n)):
        return "Protected: part of the operating system, a driver or a shared runtime."
    if any(_SYSTEM_DIR.search(str(loc or "")) for loc in locations):
        return "Protected: installed in a system folder."
    cat = classify({"name": name})
    if cat in _SECURITY:
        return f"Protected: {_SECURITY[cat]}."
    own = settings_of(tenant_settings)
    if cat in own["categories"]:
        return f"Protected: a {EDITABLE_CATEGORIES[cat]} tool (your protected list)."
    for i in own["items"]:
        if norm(i["name"]) == n and (not i["publisher"] or norm(i["publisher"]) == p):
            return "Protected: on your protected list."
    return None


def uninstall_on(tenant_settings: Optional[Dict[str, Any]]) -> bool:
    return settings_of(tenant_settings)["uninstall"]


def view(tenant_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    s = settings_of(tenant_settings)
    return {**s, "builtin": BUILTIN,
            "category_choices": [{"key": k, "label": v} for k, v in EDITABLE_CATEGORIES.items()]}

