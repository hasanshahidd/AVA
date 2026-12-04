"""Config compliance rules, per vendor driver, evaluated on the stored (masked) running config.

A rule is `present` (a line matching the regex must exist) or `absent` (no line may match), or a function for the
few that need structure. Patterns run with re.MULTILINE | re.IGNORECASE. Secrets are masked before storage, so a
default SNMP community is recognised by the masking marker (service.WELL_KNOWN).
CIS names refer to the CIS Benchmarks for the platform where one recommendation obviously matches.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple, Union

WELL_KNOWN = "<masked:well-known>"
_IOS = ("cisco_ios",)
_CISCO = ("cisco_ios", "cisco_nxos")
_IOS_LIKE = ("cisco_asa", "cisco_sb", "arista", "dell_os10", "ruckus_icx", "allied", "alcatel")   # 'ntp server <ip>'
_LOG_LIKE = ("cisco_sb", "arista", "dell_os10", "ruckus_icx")                              # 'logging host|server <ip>'
_JUNOS = ("juniper", "juniper_srx")
_EDGE = ("ubiquiti", "vyos")


def _telnet(key: str, vendors: Tuple[str, ...], mode: str, rx: str, fix: str) -> "Rule":
    return Rule(key, "Telnet disabled", vendors, (mode, rx), "high", "Telnet sends logins and the whole session in clear text.", fix)


def _ntp(key: str, vendors: Tuple[str, ...], rx: str, fix: str) -> "Rule":
    return Rule(key, "NTP server configured", vendors, ("present", rx), "low",
                "Without a common time source, logs from different devices cannot be correlated.", fix)


def _syslog(key: str, vendors: Tuple[str, ...], rx: str, fix: str) -> "Rule":
    return Rule(key, "Remote logging host configured", vendors, ("present", rx), "medium",
                "Logs kept only on the device are lost on reboot and can be erased by an attacker.", fix)


@dataclass(frozen=True)
class Rule:
    key: str
    title: str
    vendors: Tuple[str, ...]                  # driver keys, ("*",) = every vendor
    check: Union[Tuple[str, str], Callable[[str], Optional[str]]]   # ("present"|"absent", regex) or fn -> failure detail
    severity: str
    why: str
    fix: str
    cis: Optional[str] = None


def _unused_ports(cfg: str) -> Optional[str]:
    """Physical access ports with no description, address, trunk or bundle that are not shut down."""
    bad = []
    for m in re.finditer(r"^interface ((?:Fast|Gigabit|TenGigabit|TwentyFiveGig|FortyGigabit|Hundred)\S*|Ethernet\S+)\n((?:[ \t].*\n?)*)",
                         cfg, re.M | re.I):
        body = m.group(2)
        if not re.search(r"^\s*(shutdown|description|ip address|switchport mode trunk|channel-group|no switchport)\b", body, re.M | re.I):
            bad.append(m.group(1))
    return f"{len(bad)} unused port(s) enabled: {', '.join(bad[:10])}{' …' if len(bad) > 10 else ''}" if bad else None


RULES: Tuple[Rule, ...] = (
    Rule("snmp_default_community", "No default SNMP community (public / private)", ("*",), ("absent", re.escape(WELL_KNOWN)),
         "high", "Anyone on the network can read (or with 'private', change) the device over SNMP with a well-known community.",
         "Remove the 'public' / 'private' community and use SNMPv3, or a long random community limited by an ACL.",
         "CIS Cisco IOS 1.5.2 / 1.5.3: Unset 'public' / 'private' for 'snmp-server community'"),
    # Cisco IOS / IOS-XE / NX-OS
    Rule("no_telnet", "Telnet disabled on management lines", _IOS, ("absent", r"^\s*transport input\b.*\b(telnet|all)\b"),
         "high", "Telnet sends logins and the whole session in clear text.",
         "Under every 'line vty', set 'transport input ssh'.", "CIS Cisco IOS 1.2.3: Set 'transport input ssh' for 'line vty' connections"),
    Rule("no_telnet_nxos", "Telnet feature disabled", ("cisco_nxos",), ("absent", r"^feature telnet\b"),
         "high", "Telnet sends logins and the whole session in clear text.", "Run 'no feature telnet'."),
    Rule("ssh_v2", "SSH version 2 only", _IOS, ("present", r"^ip ssh version 2\b"),
         "medium", "SSH version 1 has known cryptographic weaknesses.", "Configure 'ip ssh version 2'.",
         "CIS Cisco IOS 1.2.x: Set 'ip ssh version 2'"),
    Rule("password_encryption", "Password encryption service on", _IOS, ("present", r"^service password-encryption\b"),
         "medium", "Without it, type 0 passwords are shown in clear text in the configuration.",
         "Configure 'service password-encryption' (and prefer 'secret' over 'password').",
         "CIS Cisco IOS 2.1.x: Set 'service password-encryption'"),
    Rule("enable_secret", "Enable secret used, not enable password", _IOS,
         lambda c: None if re.search(r"^enable secret\b", c, re.M) and not re.search(r"^enable password\b", c, re.M)
         else "no 'enable secret', or a weak 'enable password' is set",
         "high", "'enable password' is stored reversibly; 'enable secret' uses a one-way hash.",
         "Configure 'enable secret <strong secret>' and remove 'enable password'.", "CIS Cisco IOS 1.1.x: Set 'enable secret'"),
    Rule("aaa_new_model", "AAA enabled", _IOS, ("present", r"^aaa new-model\b"),
         "medium", "Without AAA, logins cannot use central authentication, authorisation and accounting.",
         "Configure 'aaa new-model' with TACACS+ / RADIUS and a local fallback.", "CIS Cisco IOS 1.1.1: Enable 'aaa new-model'"),
    Rule("ntp", "NTP server configured", (*_CISCO, "hpe_aruba", "aruba_controller", *_IOS_LIKE), ("present", r"^(ntp server|sntp server)\b"),
         "low", "Without a common time source, logs from different devices cannot be correlated.",
         "Configure 'ntp server <your NTP servers>'.", "CIS Cisco IOS 2.2.x: Set 'ntp server'"),
    Rule("logging_host", "Remote logging host configured", (*_CISCO, "hpe_aruba", "aruba_controller", *_LOG_LIKE),
         ("present", r"^logging (host |server )?\d"),
         "medium", "Logs kept only on the device are lost on reboot and can be erased by an attacker.",
         "Configure 'logging host <syslog server>' (CAIVA can receive syslog).", "CIS Cisco IOS 2.1.x: Set 'logging host'"),
    Rule("banner", "Login banner set", (*_CISCO, "hpe_aruba", "aruba_controller"), ("present", r"^banner (login|motd|exec)\b"),
         "low", "A legal notice at login supports prosecution and states acceptable use.",
         "Configure 'banner login' with your legal notice.", "CIS Cisco IOS 1.3.x: Set 'banner-text' for 'banner login'"),
    Rule("http_server", "Plain HTTP management disabled", _IOS, ("absent", r"^ip http server\b"),
         "medium", "The HTTP management server sends logins in clear text.",
         "Configure 'no ip http server' (keep 'ip http secure-server' only if needed).", "CIS Cisco IOS 1.2.x: Disable 'ip http server'"),
    Rule("unused_ports_shutdown", "Unused ports shut down", _IOS, _unused_ports,
         "low", "An enabled port with nothing configured lets anyone plug in and join the network.",
         "Shut down unused ports ('shutdown') or give each used port a description.",
         "CIS Cisco IOS 3.x: Shut down unused interfaces"),
    # Juniper
    Rule("jn_no_telnet", "Telnet service disabled", _JUNOS, ("absent", r"^set system services telnet\b"),
         "high", "Telnet sends logins and the whole session in clear text.", "delete system services telnet",
         "CIS Juniper OS: Ensure Telnet is not set"),
    Rule("jn_root_ssh", "Root login over SSH denied", _JUNOS, ("present", r"^set system services ssh root-login deny\b"),
         "medium", "Direct root logins over SSH bypass per-user accountability.", "set system services ssh root-login deny",
         "CIS Juniper OS: Ensure root login over SSH is set to deny"),
    Rule("jn_http", "Plain HTTP management disabled", _JUNOS, ("absent", r"^set system services web-management http\b"),
         "medium", "J-Web over HTTP sends logins in clear text.", "delete system services web-management http"),
    Rule("jn_ntp", "NTP server configured", _JUNOS, ("present", r"^set system ntp server\b"),
         "low", "Without a common time source, logs cannot be correlated.", "set system ntp server <address>"),
    Rule("jn_syslog", "Remote syslog host configured", _JUNOS, ("present", r"^set system syslog host\b"),
         "medium", "Logs kept only on the device are lost on reboot.", "set system syslog host <address> any any"),
    Rule("jn_banner", "Login banner set", _JUNOS, ("present", r"^set system login message\b"),
         "low", "A legal notice at login states acceptable use.", 'set system login message "<notice>"'),
    # Fortinet
    Rule("fg_no_telnet", "Telnet admin access disabled", ("fortinet",), ("absent", r"set allowaccess .*\btelnet\b"),
         "high", "Telnet sends admin logins in clear text.", "Remove 'telnet' from 'set allowaccess' on every interface.",
         "CIS FortiGate: Ensure only encrypted access channels are enabled"),
    Rule("fg_no_http", "Plain HTTP admin access disabled", ("fortinet",), ("absent", r"set allowaccess .*\bhttp\b"),
         "medium", "HTTP sends admin logins in clear text.", "Remove 'http' from 'set allowaccess' (keep 'https').",
         "CIS FortiGate: Ensure only encrypted access channels are enabled"),
    Rule("fg_strong_crypto", "Strong crypto enforced", ("fortinet",), ("present", r"set strong-crypto enable\b"),
         "medium", "Weak ciphers stay allowed for admin HTTPS / SSH.", "config system global / set strong-crypto enable",
         "CIS FortiGate: Ensure only strong ciphers are used"),
    Rule("fg_ntp", "NTP sync enabled", ("fortinet",), ("present", r"set ntpsync enable\b"),
         "low", "Without a common time source, logs cannot be correlated.", "config system ntp / set ntpsync enable"),
    Rule("fg_syslog", "Remote syslog enabled", ("fortinet",),
         ("present", r"^config log syslogd setting\s*\n(?:(?!^end\b).*\n)*?\s*set status enable"),
         "medium", "Logs kept only on the device are lost and cannot be correlated.", "config log syslogd setting / set status enable"),
    Rule("fg_banner", "Pre-login banner enabled", ("fortinet",), ("present", r"set pre-login-banner enable\b"),
         "low", "A legal notice at login states acceptable use.", "config system global / set pre-login-banner enable",
         "CIS FortiGate: Ensure Pre-Login Banner is set"),
    # MikroTik
    Rule("mt_no_telnet", "Telnet service disabled", ("mikrotik",), ("present", r"^set telnet .*disabled=yes"),
         "high", "Telnet sends logins in clear text (it is on by default).", "/ip service set telnet disabled=yes"),
    Rule("mt_no_www", "Plain HTTP WebFig disabled", ("mikrotik",), ("present", r"^set www .*disabled=yes"),
         "medium", "WebFig over HTTP sends logins in clear text (on by default).", "/ip service set www disabled=yes"),
    Rule("mt_ntp", "NTP client enabled", ("mikrotik",), ("present", r"^/system ntp client\s*\nset .*enabled=yes"),
         "low", "Without a common time source, logs cannot be correlated.", "/system ntp client set enabled=yes servers=<ntp>"),
    Rule("mt_syslog", "Remote logging configured", ("mikrotik",), ("present", r"\bremote=\d"),
         "medium", "Logs kept only on the device are lost on reboot.", "/system logging action set remote remote=<syslog>"),
    # HPE / Aruba switches
    Rule("hp_no_telnet", "Telnet server disabled", ("hpe_aruba",), ("present", r"^no telnet-server\b"),
         "high", "Telnet sends logins in clear text (on by default on ProCurve / ArubaOS-Switch).", "Configure 'no telnet-server'."),
    Rule("hp_no_http", "Plain HTTP management disabled", ("hpe_aruba",), ("absent", r"^web-management plaintext\b"),
         "medium", "Web management over HTTP sends logins in clear text.", "Configure 'no web-management plaintext'."),
    # Huawei
    Rule("hw_no_telnet", "Telnet server disabled", ("huawei",), ("absent", r"^\s*telnet server enable\b"),
         "high", "Telnet sends logins in clear text.", "undo telnet server enable"),
    Rule("hw_ntp", "NTP server configured", ("huawei",), ("present", r"^\s*ntp-service unicast-server\b"),
         "low", "Without a common time source, logs cannot be correlated.", "ntp-service unicast-server <address>"),
    Rule("hw_syslog", "Remote log host configured", ("huawei",), ("present", r"^\s*info-center loghost\b"),
         "medium", "Logs kept only on the device are lost on reboot.", "info-center loghost <address>"),
    # Palo Alto
    Rule("pa_no_telnet", "Telnet management disabled", ("paloalto",), ("absent", r"\btelnet yes\b"),
         "high", "Telnet sends admin logins in clear text.", "set deviceconfig system service disable-telnet yes"),
    Rule("pa_no_http", "Plain HTTP management disabled", ("paloalto",), ("absent", r"\bdisable-http no\b"),
         "medium", "HTTP sends admin logins in clear text.", "set deviceconfig system service disable-http yes"),
    Rule("pa_ntp", "NTP servers configured", ("paloalto",), ("present", r"ntp-servers"),
         "low", "Without a common time source, logs cannot be correlated.", "set deviceconfig system ntp-servers primary-ntp-server ..."),
    # Extreme / Ubiquiti
    Rule("ex_no_telnet", "Telnet disabled", ("extreme",), ("present", r"^disable telnet\b"),
         "high", "Telnet sends logins in clear text (on by default on EXOS).", "disable telnet"),
    Rule("ex_syslog", "Remote syslog configured", ("extreme",), ("present", r"^configure syslog add\b"),
         "medium", "Logs kept only on the device are lost on reboot.", "configure syslog add <address> local7"),
    Rule("ub_no_telnet", "Telnet service disabled", _EDGE, ("absent", r"^set service telnet\b"),
         "high", "Telnet sends logins in clear text.", "delete service telnet"),
    Rule("ub_ntp", "NTP server configured", _EDGE, ("present", r"^set system ntp server\b"),
         "low", "Without a common time source, logs cannot be correlated.", "set system ntp server <address>"),
    Rule("ub_syslog", "Remote syslog host configured", _EDGE, ("present", r"^set system syslog host\b"),
         "medium", "Logs kept only on the device are lost on reboot.", "set system syslog host <address> facility all level warning"),
    # Cisco ASA / Firepower, wireless controller, Small Business
    _telnet("asa_no_telnet", ("cisco_asa",), "absent", r"^telnet \d", "Remove every 'telnet <network> <mask> <interface>' line; manage over SSH."),
    Rule("asa_ssh_v2", "SSH version 2 only", ("cisco_asa",), ("present", r"^ssh version 2\b"), "medium",
         "SSH version 1 has known cryptographic weaknesses.", "Configure 'ssh version 2'."),
    _syslog("asa_logging", ("cisco_asa",), r"^logging host \S+ \d", "logging host <interface> <syslog server>"),
    _telnet("wlc_no_telnet", ("cisco_wlc",), "present", r"^config network telnet disable\b", "config network telnet disable"),
    _syslog("wlc_syslog", ("cisco_wlc",), r"^config logging syslog host \d", "config logging syslog host <address>"),
    _ntp("wlc_ntp", ("cisco_wlc",), r"^config time ntp server \d", "config time ntp server 1 <address>"),
    _telnet("sb_no_telnet", ("cisco_sb",), "absent", r"^ip telnet server\b", "no ip telnet server"),
    # Arista, Dell OS10, Ruckus ICX, Allied Telesis, Alcatel-Lucent, Netgear, TP-Link, D-Link, Zyxel
    _telnet("ar_no_telnet", ("arista",), "absent", r"^management telnet\s*\n(?:\s+.*\n)*?\s+no shutdown", "management telnet / shutdown"),
    _telnet("d10_no_telnet", ("dell_os10",), "absent", r"^ip telnet server enable\b", "no ip telnet server enable"),
    _telnet("icx_no_telnet", ("ruckus_icx",), "present", r"^no telnet server\b", "no telnet server (Telnet is on by default)"),
    _telnet("at_no_telnet", ("allied",), "present", r"^no service telnet\b", "no service telnet (Telnet is on by default)"),
    _syslog("at_syslog", ("allied",), r"^log host \d", "log host <address>"),
    _telnet("ale_no_telnet", ("alcatel",), "absent", r"^aaa authentication telnet\b", "no aaa authentication telnet"),
    _syslog("ale_syslog", ("alcatel",), r"^swlog output socket \d", "swlog output socket <address>"),
    _telnet("ng_no_telnet", ("netgear",), "absent", r"^ip telnet server enable\b", "no ip telnet server enable"),
    _ntp("ng_ntp", ("netgear",), r"^(s?ntp server|sntp client mode)\b", "sntp server <address> / sntp client mode unicast"),
    _syslog("ng_syslog", ("netgear",), r"^logging host \d", "logging host <address>"),
    _telnet("tp_no_telnet", ("tplink",), "absent", r"^telnet enable\b", "no telnet enable"),
    _ntp("tp_ntp", ("tplink",), r"^system-time ntp\b", "system-time ntp <timezone> <ntp server> ..."),
    _syslog("tp_syslog", ("tplink",), r"^logging host index \d+ \d", "logging host index 1 <address> 6"),
    _telnet("dl_no_telnet", ("dlink",), "present", r"^disable telnet\b", "disable telnet"),
    _ntp("dl_ntp", ("dlink",), r"^config sntp primary \d", "config sntp primary <address> / enable sntp"),
    _syslog("dl_syslog", ("dlink",), r"^create syslog host \d+ ipaddress \d", "create syslog host 1 ipaddress <address> state enable"),
    _telnet("zy_no_telnet", ("zyxel",), "absent", r"^ip telnet server\b", "no ip telnet server"),
    _ntp("zy_ntp", ("zyxel",), r"^ntp server\b", "ntp server <address>"),
    _syslog("zy_syslog", ("zyxel",), r"^logging (system-log )?syslog server", "logging syslog server <address>"),
    # firewalls / load balancers
    _telnet("sw_no_telnet", ("sonicwall",), "absent", r"^\s*management telnet\b", "On every interface: no management telnet."),
    _ntp("sw_ntp", ("sonicwall",), r"^\s*ntp\b(?:.*\n)*?\s*server \S+", "time / ntp / server <address>"),
    _syslog("sw_syslog", ("sonicwall",), r"^\s*syslog\b(?:.*\n)*?\s*server ", "log / syslog / server <address>"),
    _telnet("cp_no_telnet", ("checkpoint",), "absent", r"^set net-access telnet on\b", "set net-access telnet off"),
    _ntp("cp_ntp", ("checkpoint",), r"^set ntp server (primary|secondary) \S+", "set ntp server primary <address> version 4 / set ntp active on"),
    _syslog("cp_syslog", ("checkpoint",), r"^add syslog log-remote-address \S+", "add syslog log-remote-address <address> level info"),
    _ntp("f5_ntp", ("f5",), r"^sys ntp \{.*\bservers \{ ?\S", "tmsh modify sys ntp servers add { <address> }"),
    _syslog("f5_syslog", ("f5",), r"^sys syslog \{.*\bremote-servers \{ ?\S", "tmsh modify sys syslog remote-servers add { ... }"),
    Rule("f5_ssh_allow", "SSH limited to admin networks", ("f5",), ("absent", r"^sys sshd \{.*\ballow \{ ?(all|ALL)\b"), "medium",
         "SSH to the management plane from anywhere exposes it to password guessing.",
         "tmsh modify sys sshd allow replace-all-with { <admin networks> }"),
    _telnet("ns_no_telnet", ("citrix_adc",), "absent", r"^set ns ip .*-telnet ENABLED\b", "set ns ip <NSIP> -telnet DISABLED"),
    _ntp("ns_ntp", ("citrix_adc",), r"^add ntp server \S+", "add ntp server <address> / enable ntp sync"),
    _syslog("ns_syslog", ("citrix_adc",), r"^add audit syslogAction \S+ \d", "add audit syslogAction <name> <address> -logLevel ALL"),
)
BY_KEY: Dict[str, Rule] = {r.key: r for r in RULES}


def for_driver(driver: Optional[str]) -> List[Rule]:
    return [r for r in RULES if "*" in r.vendors or driver in r.vendors]


def evaluate(cfg: str, driver: Optional[str]) -> List[Dict[str, Optional[str]]]:
    """[{rule, status: pass|fail, detail}] for every rule of this vendor."""
    out = []
    for r in for_driver(driver):
        if callable(r.check):
            detail = r.check(cfg)
        else:
            mode, rx = r.check
            m = re.search(rx, cfg, re.M | re.I)
            detail = (f"found: {m.group(0).strip()[:200]}" if m else None) if mode == "absent" else (None if m else "not configured")
        out.append({"rule": r.key, "status": "fail" if detail else "pass", "detail": detail})
    return out


def score(results: List[Dict[str, Optional[str]]]) -> Optional[float]:
    return round(100.0 * sum(r["status"] == "pass" for r in results) / len(results), 1) if results else None


def describe(key: str) -> Dict[str, Optional[str]]:
    r = BY_KEY.get(key)
    return {"title": r.title, "severity": r.severity, "why": r.why, "fix": r.fix, "cis": r.cis} if r else {"title": key}
