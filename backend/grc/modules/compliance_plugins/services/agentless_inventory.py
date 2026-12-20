"""Agentless software inventory — the no-agent twin of the agent's
inventory_windows / inventory_linux collectors.

The agent heartbeat path (grc/modules/agents/router.py) collects a 3-layer
software inventory ON the box and POSTs it; the cloud enriches it into the
asset's detected_software_json, which drives the "Applications on this host"
panel. Agentless hosts had no equivalent — this module closes that gap.

Given a host's stored IntegrationConnection credential, it runs the SAME
probe REMOTELY (WinRM run_ps for Windows, SSH exec for Linux), parses the
output into the identical {name, version, source} shape, and feeds the
identical enrich_inventory() → asset.detected_software_json. Downstream
(panel, promotion, composite score) is unchanged — only the collection
transport differs.

Read-only: the probes only read the registry / installed packages /
listening sockets. Nothing here writes to the remote host.
"""
from __future__ import annotations

from grc.services.asset_change_log import change_source
import io
import json
import logging
import re
import shlex
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from grc.models import IntegrationConnection, ITAsset
from grc.modules.compliance_plugins.services.credentials import (
    resolve_credentials_for_connection,
)
from grc.modules.compliance_plugins.services.software_normaliser import (
    enrich_inventory,
    preserve_promotions,
)
# Discovery-status contract for the deep-inventory sections written onto
# asset.platform_properties (see platform_collectors/status.py).
from grc.modules.asset_discovery.services.platform_collectors import (
    discovered, section, PERMISSION_DENIED, NOT_SUPPORTED, NOT_APPLICABLE,
    UNAVAILABLE, ERROR, classify_error, collect_section,
)

logger = logging.getLogger(__name__)

try:
    import winrm  # type: ignore
    WINRM_AVAILABLE = True
except Exception:  # noqa: BLE001
    WINRM_AVAILABLE = False

try:
    import paramiko  # type: ignore
    PARAMIKO_AVAILABLE = True
except Exception:  # noqa: BLE001
    PARAMIKO_AVAILABLE = False


# Same read-only PowerShell probe the agent runs locally (inventory_windows),
# emitting one compact JSON object with the 3-layer software inventory. Kept
# in sync deliberately as a copy so the backend has no import dependency on
# the agent package.
def _compact_ps(script: str) -> str:
    """Leading spaces, blank lines and whole-line # comments dropped: PowerShell ignores them, and WinRM sends the
    script on a command line capped near 8 KB once encoded. Only for scripts without here-strings or continuations."""
    return "\n".join(t for t in (line.strip() for line in script.splitlines()) if t and not t.startswith("#"))


# The probe writes UTF-8 (WinRM otherwise returns the legacy code page: accented names garble). It must stay under
# the WinRM command-line limit once encoded (tests/test_agentless_apps.py checks every Windows script).
_WIN_PROBE_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ProgressPreference = 'SilentlyContinue'
# The agent's own list: 64-bit, 32-bit and every loaded user's hive (agent/software_inventory.go winSoftwarePS).
$u = 'Microsoft\Windows\CurrentVersion\Uninstall\*'
$k = @("HKLM:\SOFTWARE\$u","HKLM:\SOFTWARE\WOW6432Node\$u")
Get-ChildItem Registry::HKEY_USERS | Where-Object { $_.PSChildName -match '^S-1-5-21-[\d-]+$' } | ForEach-Object { $k += "Registry::$($_.Name)\Software\$u" }
$apps = Get-ItemProperty $k | Where-Object { $_.DisplayName } | ForEach-Object {
  [pscustomobject]@{ name = "$($_.DisplayName)"; version = "$($_.DisplayVersion)"; publisher = "$($_.Publisher)"; l = "$($_.InstallLocation)"; d = "$($_.InstallDate)"; u = [int]($_.PSPath -match 'HKEY_USERS'); source = 'registry' }
}
$roles = @()
if (Get-Command Get-WindowsFeature -ErrorAction SilentlyContinue) {
  $roles = Get-WindowsFeature | Where-Object { $_.Installed } | ForEach-Object {
    [pscustomobject]@{ name = "$($_.Name)"; version = $null; source = 'windows_role' }
  }
}
$listen = @()
if (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue) {
  $listen = Get-NetTCPConnection -State Listen |
    Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object {
      $proc = Get-Process -Id $_ -ErrorAction SilentlyContinue
      if ($proc) { [pscustomobject]@{ name = "$($proc.ProcessName)"; version = $null; source = 'listening_process' } }
    }
}
$software = @(); $software += $apps; $software += $roles; $software += $listen
# Hardware inventory — read-only CIM queries (CPU / RAM / disk / OEM / serial).
$hw = @{}
try {
  $cs   = Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue
  $cpu  = (Get-CimInstance Win32_Processor  -ErrorAction SilentlyContinue | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
  $bios = Get-CimInstance Win32_BIOS        -ErrorAction SilentlyContinue
  $disk = (Get-CimInstance Win32_DiskDrive  -ErrorAction SilentlyContinue | Measure-Object -Property Size -Sum).Sum
  # Identity + network facts the machine also knows: the interactively logged-on
  # user (→ Assigned User), the primary IP-enabled NIC's MAC, and the FQDN.
  $net  = Get-CimInstance Win32_NetworkAdapterConfiguration -ErrorAction SilentlyContinue | Where-Object { $_.IPEnabled } | Select-Object -First 1
  $fqdn = if ($cs.Domain -and $cs.Domain -ne 'WORKGROUP') { "$($cs.DNSHostName).$($cs.Domain)" } else { "$($cs.DNSHostName)" }
  $hw = @{
    cpu_cores     = [int]$cpu
    memory_gb     = if ($cs)   { [int][math]::Round($cs.TotalPhysicalMemory / 1GB) } else { 0 }
    storage_gb    = if ($disk) { [int][math]::Round($disk / 1GB) } else { 0 }
    manufacturer  = "$($cs.Manufacturer)"
    model         = "$($cs.Model)"
    serial_number = "$($bios.SerialNumber)"
    assigned_user = "$($cs.UserName)"
    fqdn          = "$fqdn"
    host_name     = "$($cs.Name)"
    primary_mac   = "$($net.MACAddress)"
  }
} catch {}
@{ installed_software = @($software); hardware = $hw } | ConvertTo-Json -Depth 4 -Compress
"""

# One round-trip Linux probe: os-release + packages (dpkg|rpm) + listening
# sockets, fenced by markers we split on. Read-only.
_LINUX_PROBE_SH = (
    # The agent's own queries (agent/software_inventory.go): the source package and, on rpm, release, epoch and
    # module are what the CVE feeds are keyed by. An old rpm rejects a query that names MODULARITYLABEL.
    "echo '===DPKG==='; dpkg-query -W -f='${Package}\\t${Version}\\t${Maintainer}\\t${db:Status-Status}"
    "\\t${source:Package}\\t${source:Version}\\n' 2>/dev/null; "
    "echo '===RPM==='; Q='%{NAME}\\t%{VERSION}\\t%{VENDOR}\\t%{INSTALLTIME}\\t%{RELEASE}\\t%{EPOCH}\\t%{SOURCERPM}'; "
    "rpm -qa --qf \"$Q\\t%{MODULARITYLABEL}\\n\" 2>/dev/null || rpm -qa --qf \"$Q\\n\" 2>/dev/null; "
    "echo '===LISTEN==='; { ss -tlnpH 2>/dev/null || ss -tlnp 2>/dev/null; }; "
    # Hardware inventory — no root needed (nproc / /proc / lsblk / DMI sysfs).
    "echo '===HARDWARE==='; "
    "echo \"cpu_cores=$(nproc 2>/dev/null)\"; "
    "echo \"memory_kb=$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null)\"; "
    "echo \"storage_bytes=$(lsblk -bdno SIZE 2>/dev/null | awk '{s+=$1} END{print s}')\"; "
    "echo \"manufacturer=$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)\"; "
    "echo \"model=$(cat /sys/class/dmi/id/product_name 2>/dev/null)\"; "
    "echo \"serial=$(cat /sys/class/dmi/id/product_serial 2>/dev/null)\"; "
    # Identity — hostname, FQDN, and the default-route interface's MAC. The DMI
    # probe alone never captured these, so a wizard-added host kept the IP as a
    # placeholder host_name with blank FQDN/MAC. A rescan now fills all three.
    "echo \"host_name=$(hostname 2>/dev/null)\"; "
    "echo \"fqdn=$(hostname -f 2>/dev/null)\"; "
    "echo \"primary_mac=$(cat /sys/class/net/$(ip route show default 2>/dev/null | awk '{print $5; exit}')/address 2>/dev/null)\""
)

_SS_PROC_RE = re.compile(r'\(\("([^"]+)"')


def _parse_windows(stdout: str) -> list[dict[str, Any]]:
    """Parse the WinRM probe's JSON into raw {name,version,source} items."""
    out = (stdout or "").strip()
    if not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    raw = data.get("installed_software") if isinstance(data, dict) else None
    if isinstance(raw, dict):       # ConvertTo-Json collapses a 1-element array
        raw = [raw]
    elif not isinstance(raw, list):
        raw = []
    rows = []
    for e in raw:
        if not isinstance(e, dict) or not e.get("name"):
            continue
        row = {"name": e.get("name"), "version": (e.get("version") or None),
               "publisher": (e.get("publisher") or None), "source": e.get("source")}
        if "u" in e:   # an uninstall entry: the agent's field names
            row.update(_present(install_location=str(e.get("l") or "").strip().rstrip("\\"), install_date=_iso_day(e.get("d")),
                                scope="per-user" if e["u"] else "machine"))
        rows.append(row)
    return rows


def _present(**fields) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v}


def _iso_day(v: Any) -> Optional[str]:
    """20241105 (Windows) or epoch seconds (rpm) -> 2024-11-05, as the agent writes it."""
    v = str(v or "").strip()
    if not v.isdigit():
        return v[:10] if re.match(r"\d{4}-\d\d-\d\d", v) else None
    if len(v) == 8:
        return f"{v[:4]}-{v[4:6]}-{v[6:]}"
    return datetime.fromtimestamp(int(v), timezone.utc).strftime("%Y-%m-%d") if len(v) in (9, 10) else None


def _package_row(line: str, src: str) -> Optional[dict[str, Any]]:
    """One dpkg / rpm query line in the agent's row shape; None for a blank line or a removed package."""
    c = ["" if v.strip() == "(none)" else v.strip() for v in line.split("\t")] + [""] * 8
    row = {"name": c[0], "version": c[1] or None, "source": src, "scope": "package", **_present(publisher=c[2])}
    if not c[0]:
        return None
    if src == "dpkg":
        return None if c[3] not in ("", "installed") else {**row, **_present(source_package=c[4], source_version=c[5])}
    source = c[6].removesuffix(".src.rpm").rsplit("-", 2)   # openssl-1.1.1k-5.el8.src.rpm
    if len(source) == 3:
        row.update(source_package=source[0], source_version=f"{source[1]}-{source[2]}")
    return {**row, **_present(install_date=_iso_day(c[3]), release=c[4], epoch=c[5], module=c[7])}


def _parse_linux(stdout: str) -> list[dict[str, Any]]:
    """Parse the marker-fenced Linux probe into raw {name,version,source}."""
    text = stdout or ""
    # Carve the three sections out by marker.
    def _section(name: str) -> str:
        start = text.find(f"==={name}===")
        if start < 0:
            return ""
        start += len(f"==={name}===")
        nxt = min(
            (p for p in (text.find("===DPKG===", start), text.find("===RPM===", start),
                         text.find("===LISTEN===", start)) if p >= 0),
            default=len(text),
        )
        return text[start:nxt]

    items: list[dict[str, Any]] = []
    for tool, src in (("DPKG", "dpkg"), ("RPM", "rpm")):
        for line in _section(tool).splitlines():
            row = _package_row(line, src)
            if row:
                items.append(row)
    seen: set = set()
    for line in _section("LISTEN").splitlines():
        for m in _SS_PROC_RE.finditer(line):
            if m.group(1) not in seen:
                seen.add(m.group(1))
                items.append({"name": m.group(1), "version": None,
                              "source": "listening_process"})
    return items


# Junk OEM strings CIM / DMI return when a field is unset — treated as empty.
_HW_JUNK = {"", "to be filled by o.e.m.", "system manufacturer", "system product name",
            "default string", "none", "not specified", "not available", "0", "o.e.m.",
            "not applicable", "chassis manufacture", "unknown"}


def _clean_hw(raw: dict) -> dict[str, Any]:
    """Normalise a raw hardware dict → {cpu_cores, memory_gb, storage_gb (ints>0),
    manufacturer, model, serial_number (clean strings)}, dropping junk/empties."""
    out: dict[str, Any] = {}
    for k in ("cpu_cores", "memory_gb", "storage_gb"):
        try:
            v = int(float(raw.get(k)))
            if v > 0:
                out[k] = v
        except (TypeError, ValueError):
            pass
    for k in ("manufacturer", "model", "serial_number", "assigned_user", "fqdn", "primary_mac", "host_name",
              "os_version"):
        v = str(raw.get(k) or "").strip()
        if v and v.lower() not in _HW_JUNK:
            out[k] = v[:255]
    if "primary_mac" in out:   # one MAC format on every path (aa:bb:cc:dd:ee:ff), so the resolver and connectors match it
        from grc.modules.asset_discovery.services.dhcp_enrich import normalize_mac
        mac = normalize_mac(out.pop("primary_mac"))
        if mac:
            out["primary_mac"] = mac
    return out


def _parse_hardware_windows(stdout: str) -> dict[str, Any]:
    """Pull the `hardware` object out of the WinRM probe JSON."""
    try:
        data = json.loads((stdout or "").strip())
    except json.JSONDecodeError:
        return {}
    hw = data.get("hardware") if isinstance(data, dict) else None
    return _clean_hw(hw) if isinstance(hw, dict) else {}


def _parse_hardware_linux(stdout: str) -> dict[str, Any]:
    """Parse the `===HARDWARE===` key=value block from the Linux probe."""
    text = stdout or ""
    start = text.find("===HARDWARE===")
    if start < 0:
        return {}
    kv: dict[str, str] = {}
    for line in text[start + len("===HARDWARE==="):].splitlines():
        key, sep, val = line.partition("=")
        if sep and key.strip():
            kv[key.strip()] = val.strip()
    raw: dict[str, Any] = {
        "cpu_cores": kv.get("cpu_cores"),
        "manufacturer": kv.get("manufacturer"),
        "model": kv.get("model"),
        "serial_number": kv.get("serial"),
        "host_name": kv.get("host_name"),
        "fqdn": kv.get("fqdn"),
        "primary_mac": kv.get("primary_mac"),
    }
    try:
        mk = int(kv.get("memory_kb") or 0)
        if mk > 0:
            raw["memory_gb"] = round(mk / 1024 / 1024)
    except ValueError:
        pass
    try:
        sb = int(kv.get("storage_bytes") or 0)
        if sb > 0:
            raw["storage_gb"] = round(sb / 1_000_000_000)
    except ValueError:
        pass
    return _clean_hw(raw)


def collect_windows(credentials: dict, timeout: int = 60) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run the Windows inventory probe over WinRM. Returns (software, hardware),
    or raises RuntimeError with a human cause on connection/transport failure."""
    if not WINRM_AVAILABLE:
        raise RuntimeError("pywinrm is not installed on this server")
    endpoint = credentials.get("winrm_endpoint")
    username = credentials.get("winrm_username")
    password = credentials.get("winrm_password")
    if not endpoint or not username or not password:
        raise RuntimeError("WinRM credentials missing (endpoint/username/password)")
    session = winrm.Session(
        endpoint,
        auth=(username, password),
        transport=(credentials.get("winrm_transport") or "ntlm").lower(),
        server_cert_validation=(credentials.get("winrm_server_cert_validation") or "validate").lower(),
        ca_trust_path=credentials.get("winrm_ca_trust_path"),
        read_timeout_sec=timeout + 5,
        operation_timeout_sec=timeout,
    )
    r = session.run_ps(_compact_ps(_WIN_PROBE_PS))
    if int(r.status_code) != 0:
        err = (r.std_err or b"").decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"WinRM inventory probe failed (rc={r.status_code}): {err}")
    out = (r.std_out or b"").decode("utf-8", errors="replace")
    return _parse_windows(out), _parse_hardware_windows(out)


def collect_windows_wmi(credentials: dict, timeout: int = 60) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Windows inventory over WMI (DCOM/RPC) — an alternative to WinRM for hosts
    where WinRM is disabled but DCOM (135 + the dynamic RPC range) is reachable.
    Returns (software, hardware) in the SAME shape as ``collect_windows`` so the
    rest of the promote/collect pipeline is identical.

    ponytail: this is a version/environment-sensitive DCOM path built from
    impacket's documented WMI usage — SMOKE-TEST it against a live Windows host
    before trusting it (impacket over NTLM must reach 135 + the RPC range, and the
    account needs remote-WMI rights). Software uses Win32_Product, which is the
    native WMI product class but is slow and misses non-MSI apps — the StdRegProv
    Uninstall-key enumeration is the richer upgrade path."""
    try:
        from impacket.dcerpc.v5.dcomrt import DCOMConnection
        from impacket.dcerpc.v5.dcom import wmi
        from impacket.dcerpc.v5.dcom.wmi import CLSID_WbemLevel1Login, IID_IWbemLevel1Login
        from impacket.dcerpc.v5.dtypes import NULL
    except ImportError:
        raise RuntimeError("impacket is not installed on this server (needed for WMI)")

    host = credentials.get("wmi_host")
    username = credentials.get("wmi_username")
    password = credentials.get("wmi_password")
    domain = credentials.get("wmi_domain") or ""
    if not host or not username or not password:
        raise RuntimeError("WMI credentials missing (host/username/password)")

    dcom = None
    try:
        dcom = DCOMConnection(host, username, password, domain, "", "", None, oxidResolver=True)
        iInterface = dcom.CoCreateInstanceEx(CLSID_WbemLevel1Login, IID_IWbemLevel1Login)
        login = wmi.IWbemLevel1Login(iInterface)
        services = login.NTLMLogin("//./root/cimv2", NULL, NULL)
        login.RemRelease()

        def _q(wql: str) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            try:
                it = services.ExecQuery(wql)
            except Exception:
                return rows
            while True:
                try:
                    obj = it.Next(0xffffffff, 1)[0]
                except Exception:
                    break
                props = obj.getProperties()
                rows.append({k: props[k].get("value") for k in props})
            return rows

        cs = (_q("SELECT Manufacturer,Model,Name,Domain,NumberOfLogicalProcessors,TotalPhysicalMemory FROM Win32_ComputerSystem") or [{}])[0]
        os_ = (_q("SELECT Caption,CSName FROM Win32_OperatingSystem") or [{}])[0]
        bios = (_q("SELECT SerialNumber FROM Win32_BIOS") or [{}])[0]
        cores = sum(int(r.get("NumberOfCores") or 0) for r in _q("SELECT NumberOfCores FROM Win32_Processor")) or None
        disk_bytes = sum(int(r.get("Size") or 0) for r in _q("SELECT Size,DriveType FROM Win32_LogicalDisk WHERE DriveType=3"))
        macs = [r.get("MACAddress") for r in _q("SELECT MACAddress,IPEnabled FROM Win32_NetworkAdapterConfiguration WHERE IPEnabled=TRUE") if r.get("MACAddress")]
        mem_bytes = int(cs.get("TotalPhysicalMemory") or 0)
        _dom = str(cs.get("Domain") or "")
        raw_hw = {
            "cpu_cores": cores or (int(cs.get("NumberOfLogicalProcessors")) if cs.get("NumberOfLogicalProcessors") else None),
            "manufacturer": cs.get("Manufacturer"),
            "model": cs.get("Model"),
            "serial_number": bios.get("SerialNumber"),
            "host_name": os_.get("CSName") or cs.get("Name"),
            # WMI has no shell for os_detector — collect_host derives the OS from this.
            "os_version": os_.get("Caption"),
            "fqdn": (f"{cs.get('Name')}.{_dom}" if cs.get("Name") and "." in _dom else None),
            "primary_mac": (macs[0] if macs else None),
            "memory_gb": (round(mem_bytes / 1024 / 1024 / 1024) or None) if mem_bytes else None,
            "storage_gb": (round(disk_bytes / 1_000_000_000) or None) if disk_bytes else None,
        }
        software = [
            {"name": r.get("Name"), "version": (r.get("Version") or None), "source": (r.get("Vendor") or "wmi")}
            for r in _q("SELECT Name,Version,Vendor FROM Win32_Product") if r.get("Name")
        ]
        return software, _clean_hw(raw_hw)
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"WMI collection failed: {str(e)[:200]}")
    finally:
        if dcom is not None:
            try:
                dcom.disconnect()
            except Exception:
                pass


def collect_linux(credentials: dict, timeout: int = 30) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run the Linux inventory probe over SSH. Returns (software, hardware),
    or raises RuntimeError on connection/auth failure."""
    client = _ssh_client(credentials, timeout)
    try:
        _in, out, _err = client.exec_command(with_sudo(_LINUX_PROBE_SH), timeout=timeout)
        stdout = out.read().decode("utf-8", errors="replace")
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    return _parse_linux(stdout), _parse_hardware_linux(stdout)


def with_sudo(script: str) -> str:
    """`script` as root when the login has passwordless sudo, else as the login, unchanged.
    Root reads what the agent (root) reads: `sshd -T`, other users' home folders. `sudo -n`
    fails fast and never prompts (the oscap runner's probe); a requiretty sudoers fails it too."""
    return ("if sudo -n true 2>/dev/null; then exec sudo -n \"$(command -v bash || echo /bin/sh)\" -c "
            + shlex.quote(script) + "; fi\n" + script)


def _ssh_client(credentials: dict, timeout: int = 30):
    """A connected paramiko client for the host's SSH login (caller closes it). Raises RuntimeError when paramiko
    or the credentials are missing; connect/auth failures propagate."""
    if not PARAMIKO_AVAILABLE:
        raise RuntimeError("paramiko is not installed on this server")
    host = credentials.get("ssh_host")
    user = credentials.get("ssh_username")
    password = credentials.get("ssh_password")
    pkey_pem = credentials.get("ssh_private_key")
    if not host or not user or not (password or pkey_pem):
        raise RuntimeError("SSH credentials missing (host/username/secret)")

    client = paramiko.SSHClient()
    try:
        client.load_system_host_keys()
    except Exception:  # noqa: BLE001
        pass
    if credentials.get("ssh_known_hosts"):
        try:
            client.get_host_keys().load(io.StringIO(credentials["ssh_known_hosts"]))
        except Exception:  # noqa: BLE001
            pass
    accept_unknown = str(credentials.get("ssh_accept_unknown_hosts", "")).lower() in ("1", "true", "yes")
    client.set_missing_host_key_policy(
        paramiko.AutoAddPolicy() if accept_unknown else paramiko.RejectPolicy()
    )
    try:
        kwargs: dict[str, Any] = dict(
            hostname=host, port=int(credentials.get("ssh_port") or 22),
            username=user, timeout=timeout, banner_timeout=timeout,
            auth_timeout=timeout, look_for_keys=False, allow_agent=False,
        )
        if pkey_pem:
            try:
                kwargs["pkey"] = paramiko.RSAKey.from_private_key(io.StringIO(pkey_pem))
            except paramiko.SSHException:
                kwargs["pkey"] = paramiko.Ed25519Key.from_private_key(io.StringIO(pkey_pem))
        else:
            kwargs["password"] = password
        client.connect(**kwargs)
    except Exception:
        client.close()
        raise
    return client


# ─────────────────────────────────────────────────────────────────────────────
# DEEP host inventory — structured, OS-appropriate sections for
# asset.platform_properties. This is ADDITIVE: the flat-column + software +
# posture path above is untouched. A second read-only probe (heavier than the
# summary one) pulls per-DIMM / per-disk / per-NIC / services / security detail
# and returns it as {section: {"status","data","note?"}} sections wrapped with
# the discovery-status contract, so a permission-denied block degrades to a
# tagged empty section instead of failing the whole collect.
# ─────────────────────────────────────────────────────────────────────────────

# One PowerShell round-trip that builds an ordered map of deep sections. Every
# block is isolated in `S {}` (try/catch): a denied/failed block records its
# error and the rest still return. Read-only CIM/registry queries only.
_WIN_DEEP_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ProgressPreference = 'SilentlyContinue'
function S([ScriptBlock]$b) {
  $d = $null; $e = $null
  try { $d = & $b } catch { $e = "$($_.Exception.Message)" }
  @{ data = $d; error = $e }
}
$out = [ordered]@{}

$out.identity = S {
  $cs   = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop
  $csp  = Get-CimInstance Win32_ComputerSystemProduct -ErrorAction SilentlyContinue
  $bios = Get-CimInstance Win32_BIOS -ErrorAction SilentlyContinue
  $fqdn = if ($cs.Domain -and $cs.Domain -ne 'WORKGROUP') { "$($cs.DNSHostName).$($cs.Domain)" } else { "$($cs.DNSHostName)" }
  @{
    hostname       = "$($cs.DNSHostName)"
    fqdn           = "$fqdn"
    domain         = "$($cs.Domain)"
    part_of_domain = [bool]$cs.PartOfDomain
    workgroup      = "$($cs.Workgroup)"
    manufacturer   = "$($cs.Manufacturer)"
    model          = "$($cs.Model)"
    serial         = "$($bios.SerialNumber)"
    uuid           = "$($csp.UUID)"
    bios_serial    = "$($bios.SerialNumber)"
  }
}

$out.os = S {
  $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
  $cs = Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue
  $up = (Get-Date) - $os.LastBootUpTime
  @{
    edition        = "$($os.Caption)"
    version        = "$($os.Version)"
    build          = "$($os.BuildNumber)"
    ubr            = "$((Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' -ErrorAction SilentlyContinue).UBR)"
    architecture   = "$($os.OSArchitecture)"
    install_date   = "$($os.InstallDate)"
    last_boot      = "$($os.LastBootUpTime)"
    uptime_hours   = [int]$up.TotalHours
    timezone       = "$((Get-TimeZone -ErrorAction SilentlyContinue).Id)"
    domain         = "$($cs.Domain)"
    part_of_domain = [bool]$cs.PartOfDomain
  }
}

$out.cpu = S {
  $procs = @(Get-CimInstance Win32_Processor -ErrorAction Stop)
  $f = $procs[0]
  @{
    manufacturer       = "$($f.Manufacturer)"
    model              = "$($f.Name)".Trim()
    architecture       = "$($f.AddressWidth)-bit"
    physical_cores     = [int]($procs | Measure-Object -Property NumberOfCores -Sum).Sum
    logical_processors = [int]($procs | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
    sockets            = $procs.Count
    clock_mhz          = [int]$f.MaxClockSpeed
  }
}

$out.memory = S {
  $dimms = @(Get-CimInstance Win32_PhysicalMemory -ErrorAction Stop)
  @{
    total_gb = [int][math]::Round((($dimms | Measure-Object -Property Capacity -Sum).Sum) / 1GB)
    dimms = @($dimms | ForEach-Object { @{
      slot         = "$($_.DeviceLocator)"
      capacity_gb  = [int][math]::Round($_.Capacity / 1GB)
      manufacturer = "$($_.Manufacturer)".Trim()
      part_number  = "$($_.PartNumber)".Trim()
      serial       = "$($_.SerialNumber)".Trim()
      speed_mhz    = [int]$_.Speed
      type         = "$($_.SMBIOSMemoryType)"
    } })
  }
}

$out.firmware = S {
  $bb   = Get-CimInstance Win32_BaseBoard -ErrorAction SilentlyContinue
  $bios = Get-CimInstance Win32_BIOS -ErrorAction Stop
  $ft   = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control' -Name 'PEFirmwareType' -ErrorAction SilentlyContinue).PEFirmwareType
  $mode = if ($ft -eq 2) { 'UEFI' } elseif ($ft -eq 1) { 'Legacy' } else { 'Unknown' }
  @{
    motherboard = @{ manufacturer = "$($bb.Manufacturer)"; product = "$($bb.Product)"; serial = "$($bb.SerialNumber)" }
    bios        = @{ vendor = "$($bios.Manufacturer)"; version = "$($bios.SMBIOSBIOSVersion)"; date = "$($bios.ReleaseDate)"; mode = "$mode" }
  }
}

$out.gpu = S {
  @(Get-CimInstance Win32_VideoController -ErrorAction Stop | ForEach-Object { @{
    vendor         = "$($_.AdapterCompatibility)"
    model          = "$($_.Name)"
    vram_mb        = $(if ($_.AdapterRAM -and $_.AdapterRAM -gt 0) { [int][math]::Round($_.AdapterRAM / 1MB) } else { $null })
    driver_version = "$($_.DriverVersion)"
    driver_date    = "$($_.DriverDate)"
  } })
}

$out.storage = S {
  $phys = $null
  try {
    $phys = @(Get-PhysicalDisk -ErrorAction Stop | ForEach-Object { @{
      model      = "$($_.FriendlyName)"
      serial     = "$($_.SerialNumber)".Trim()
      size_gb    = [int][math]::Round($_.Size / 1GB)
      media_type = "$($_.MediaType)"
      bus_type   = "$($_.BusType)"
    } })
  } catch {
    $phys = @(Get-CimInstance Win32_DiskDrive -ErrorAction SilentlyContinue | ForEach-Object { @{
      model      = "$($_.Model)"
      serial     = "$($_.SerialNumber)".Trim()
      size_gb    = [int][math]::Round($_.Size / 1GB)
      media_type = "$($_.MediaType)"
      bus_type   = "$($_.InterfaceType)"
    } })
  }
  $vols = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' -ErrorAction SilentlyContinue | ForEach-Object { @{
    drive_letter = "$($_.DeviceID)"
    filesystem   = "$($_.FileSystem)"
    capacity_gb  = [int][math]::Round($_.Size / 1GB)
    free_gb      = [int][math]::Round($_.FreeSpace / 1GB)
  } })
  @{ physical_disks = @($phys); volumes = $vols }
}

$out.network = S {
  $cfgs = @(Get-CimInstance Win32_NetworkAdapterConfiguration -ErrorAction Stop | Where-Object { $_.MACAddress })
  @($cfgs | ForEach-Object {
    $c = $_
    $ad = Get-CimInstance Win32_NetworkAdapter -Filter "Index=$($c.Index)" -ErrorAction SilentlyContinue
    @{
      name         = "$($ad.NetConnectionID)"
      description  = "$($c.Description)"
      mac          = "$($c.MACAddress)"
      ipv4         = @($c.IPAddress | Where-Object { $_ -and $_ -notmatch ':' })
      ipv6         = @($c.IPAddress | Where-Object { $_ -and $_ -match ':' })
      subnet       = @($c.IPSubnet)
      gateway      = @($c.DefaultIPGateway)
      dns          = @($c.DNSServerSearchOrder)
      dhcp_enabled = [bool]$c.DHCPEnabled
      speed_bps    = $(if ($ad.Speed -and $ad.Speed -gt 0 -and $ad.Speed -lt 1000000000000) { [int64]$ad.Speed } else { $null })
      status       = "$($ad.NetConnectionStatus)"
    }
  })
}

$out.services = S {
  # role services first (IIS, databases, web servers, DC roles), then the rest: the cap never drops what the inventory reads
  $role = '^(W3SVC|WAS|MSSQL|SQLAgent|SQLBrowser|MySQL|MariaDB|postgresql|OracleService|MongoDB|Redis|Apache|httpd|nginx|Tomcat|DNS|DHCPServer|NTDS|ADWS|Kdc|IISADMIN|MSExchange|CertSvc)'
  @(Get-CimInstance Win32_Service -ErrorAction Stop | Sort-Object @{ e = { $_.Name -notmatch $role } }, Name | Select-Object -First 2000 | ForEach-Object { @{
    name         = "$($_.Name)"
    display_name = "$($_.DisplayName)"
    state        = "$($_.State)"
    start_mode   = "$($_.StartMode)"
    path         = "$($_.PathName)"
    account      = "$($_.StartName)"
  } })
}

$out.defender = S {
  # A busy/starting Defender can answer with its blank placeholder (engine 0.0.0.0, signature age 65535,
  # every flag false): ask WMI directly, and if that is blank too say "unreadable" - never report zeros.
  $blank = { param($x) -not $x -or "$($x.AMEngineVersion)" -in @('', '0.0.0.0') }
  $m = Get-MpComputerStatus -ErrorAction SilentlyContinue
  if (& $blank $m) { $m = Get-CimInstance -Namespace root/Microsoft/Windows/Defender -ClassName MSFT_MpComputerStatus -ErrorAction SilentlyContinue }
  if (& $blank $m) { throw 'Defender status unreadable (Get-MpComputerStatus and WMI returned blank)' }
  @{
    antivirus_enabled   = [bool]$m.AntivirusEnabled
    realtime_protection = [bool]$m.RealTimeProtectionEnabled
    antispyware_enabled = [bool]$m.AntispywareEnabled
    tamper_protected    = [bool]$m.IsTamperProtected
    engine_version      = "$($m.AMEngineVersion)"
    signature_version   = "$($m.AntivirusSignatureVersion)"
    signature_age_days  = [int]$m.AntivirusSignatureAge
  }
}

$out.firewall = S {
  @(Get-NetFirewallProfile -ErrorAction Stop | ForEach-Object { @{
    profile          = "$($_.Name)"
    enabled          = [bool]$_.Enabled
    default_inbound  = "$($_.DefaultInboundAction)"
    default_outbound = "$($_.DefaultOutboundAction)"
  } })
}

$out.security_products = S {
  $av = @(Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct -ErrorAction SilentlyContinue | ForEach-Object {
    $st = [int]$_.productState
    @{ name = "$($_.displayName)"; enabled = (($st -band 0x1000) -ne 0); up_to_date = (($st -band 0x10) -eq 0); state_hex = ('0x{0:X}' -f $st) }
  })
  $known = @{ 'CrowdStrike Falcon'='CSFalconService'; 'SentinelOne'='SentinelAgent'; 'VMware Carbon Black'='CbDefense'; 'Microsoft Defender for Endpoint'='Sense'; 'Palo Alto Cortex XDR'='cyserver'; 'Cylance'='CylanceSvc'; 'Sophos Intercept X'='Sophos MCS Agent'; 'Trend Micro Apex One'='ntrtscan'; 'Elastic Defend'='ElasticEndpoint'; 'Tanium'='Tanium Client'; 'Cybereason'='CybereasonActiveProbe' }
  $edr = @()
  foreach ($n in $known.Keys) {
    $s = Get-Service -Name $known[$n] -ErrorAction SilentlyContinue
    if ($s) { $edr += @{ product = $n; type = 'EDR/XDR'; service = "$($s.Name)"; status = "$($s.Status)"; running = ("$($s.Status)" -eq 'Running') } }
  }
  @{ antivirus = $av; edr_xdr = $edr; edr_present = (@($edr | Where-Object { $_.running }).Count -gt 0) }
}

$out.bitlocker = S {
  @(Get-BitLockerVolume -ErrorAction Stop | ForEach-Object { @{
    mount_point           = "$($_.MountPoint)"
    protection_status     = "$($_.ProtectionStatus)"
    volume_status         = "$($_.VolumeStatus)"
    encryption_percentage = [int]$_.EncryptionPercentage
    encryption_method     = "$($_.EncryptionMethod)"
  } })
}

$out.local_users = S {
  @(Get-CimInstance Win32_UserAccount -Filter 'LocalAccount=True' -ErrorAction Stop | ForEach-Object { @{
    name      = "$($_.Name)"
    full_name = "$($_.FullName)"
    disabled  = [bool]$_.Disabled
    lockout   = [bool]$_.Lockout
    sid       = "$($_.SID)"
  } })
}

$out.local_groups = S {
  @(Get-CimInstance Win32_Group -Filter 'LocalAccount=True' -ErrorAction Stop | ForEach-Object { @{
    name        = "$($_.Name)"
    description = "$($_.Description)"
  } })
}

$out.scheduled_tasks = S {
  $t = @(Get-ScheduledTask -ErrorAction Stop)
  @{ total = $t.Count; enabled = @($t | Where-Object { "$($_.State)" -ne 'Disabled' }).Count }
}

$out.windows_update = S {
  $hf = @(Get-HotFix -ErrorAction Stop | Sort-Object InstalledOn -Descending)
  $last = $hf | Select-Object -First 1
  $daysSince = $null
  if ($last -and $last.InstalledOn) { $daysSince = [int]((New-TimeSpan -Start $last.InstalledOn -End (Get-Date)).TotalDays) }
  $all = @($hf | ForEach-Object { @{ id = "$($_.HotFixID)"; type = "$($_.Description)"; installed = "$($_.InstalledOn)" } })
  $recent = @($all | Select-Object -First 8)
  @{ hotfix_count = $hf.Count; last_hotfix = "$($last.HotFixID)"; last_installed = "$($last.InstalledOn)"; days_since_last_patch = $daysSince; recent_hotfixes = $recent; installed_hotfixes = $all }
}

# Windows' own update history (names the KBs Get-HotFix only numbers; also .NET, Defender,
# MSRT, driver updates and FAILED installs) + which servicing package each KB is (CBS).
$out.update_history = S {
  $q = (New-Object -ComObject Microsoft.Update.Session).CreateUpdateSearcher()
  $n = [Math]::Min($q.GetTotalHistoryCount(), 200)
  $pk = @{}
  Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\Packages' -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -like 'Package_for_*' } | ForEach-Object {
    $m = [regex]::Match("$((Get-ItemProperty $_.PSPath).InstallLocation)", 'KB\d{6,8}')
    if ($m.Success) { $pk[$m.Value] = (($_.PSChildName -split '~')[0]) -replace '^Package_for_', '' }
  }
  @{ packages = $pk; history = @($q.QueryHistory(0, $n) | ForEach-Object { @{ kb = [regex]::Match("$($_.Title)", 'KB\d{6,8}').Value; title = "$($_.Title)"; date = $_.Date.ToString('yyyy-MM-dd'); op = [int]$_.Operation; result = [int]$_.ResultCode; url = "$($_.SupportUrl)" } }) }
}

$out.shares = S {
  @(Get-CimInstance Win32_Share -ErrorAction Stop | ForEach-Object { @{
    name        = "$($_.Name)"
    path        = "$($_.Path)"
    description = "$($_.Description)"
    type        = "$($_.Type)"
  } })
}

$out | ConvertTo-Json -Depth 8 -Compress
"""


# Distro-aware Linux deep probe. Every command is guarded (2>/dev/null, and
# 2>&1 || true for privileged ones so a "must be root" message is CAPTURED and
# classified as permission_denied rather than lost). Sections are fenced with
# `@@SEC:name@@` markers we split on. The package manager and init system are
# detected dynamically — no Ubuntu/systemd assumption.
_LINUX_DEEP_SH = r"""
sec(){ printf '@@SEC:%s@@\n' "$1"; }
sec os_release; cat /etc/os-release 2>/dev/null
sec identity
echo "hostname=$(hostname 2>/dev/null)"
echo "fqdn=$(hostname -f 2>/dev/null)"
echo "kernel=$(uname -r 2>/dev/null)"
echo "arch=$(uname -m 2>/dev/null)"
echo "manufacturer=$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)"
echo "model=$(cat /sys/class/dmi/id/product_name 2>/dev/null)"
echo "serial=$(cat /sys/class/dmi/id/product_serial 2>/dev/null)"
echo "bios_vendor=$(cat /sys/class/dmi/id/bios_vendor 2>/dev/null)"
echo "bios_version=$(cat /sys/class/dmi/id/bios_version 2>/dev/null)"
echo "bios_date=$(cat /sys/class/dmi/id/bios_date 2>/dev/null)"
echo "boot_time=$(uptime -s 2>/dev/null)"
echo "uptime_seconds=$(awk '{print int($1)}' /proc/uptime 2>/dev/null)"
sec cpu; lscpu 2>/dev/null
sec memory; { command -v dmidecode >/dev/null 2>&1 && dmidecode -t memory 2>&1; } || echo '__NA__'
sec gpu; { command -v lspci >/dev/null 2>&1 && lspci 2>/dev/null | grep -iE 'vga|3d controller|display controller'; } || echo '__NA__'
sec storage_disks; lsblk -dn -P -o NAME,MODEL,SERIAL,SIZE,ROTA,TRAN 2>/dev/null
sec storage_mounts; df -PT 2>/dev/null | awk 'NR==1 || $2!~/tmpfs|devtmpfs|overlay|squashfs/'
sec lvm; { command -v vgs >/dev/null 2>&1 && { echo "PV:"; pvs --noheadings 2>&1; echo "VG:"; vgs --noheadings 2>&1; echo "LV:"; lvs --noheadings 2>&1; }; } || echo '__NA__'
sec raid; { test -f /proc/mdstat && grep -q 'md[0-9]' /proc/mdstat 2>/dev/null && cat /proc/mdstat 2>/dev/null; } || echo '__NA__'
sec net_addr; ip -o addr show 2>/dev/null
sec net_link; ip -o link show 2>/dev/null
sec net_route; ip route show 2>/dev/null
sec dns; grep -E '^(nameserver|search|domain)' /etc/resolv.conf 2>/dev/null
sec pkg
if command -v dpkg-query >/dev/null 2>&1; then echo "manager=dpkg"; echo "count=$(dpkg-query -f '.\n' -W 2>/dev/null | wc -l)";
elif command -v rpm >/dev/null 2>&1; then echo "manager=rpm"; echo "count=$(rpm -qa 2>/dev/null | wc -l)";
elif command -v pacman >/dev/null 2>&1; then echo "manager=pacman"; echo "count=$(pacman -Q 2>/dev/null | wc -l)";
elif command -v apk >/dev/null 2>&1; then echo "manager=apk"; echo "count=$(apk info 2>/dev/null | wc -l)";
elif command -v zypper >/dev/null 2>&1; then echo "manager=zypper"; echo "count=$(rpm -qa 2>/dev/null | wc -l)"; fi
sec services
if command -v systemctl >/dev/null 2>&1; then echo "init=systemd"; systemctl list-units --type=service --state=running --no-legend --no-pager 2>/dev/null | awk '{print $1"\trunning"}' | head -n 300;
elif command -v rc-status >/dev/null 2>&1; then echo "init=openrc"; rc-status -s 2>/dev/null | head -n 300;
elif command -v service >/dev/null 2>&1; then echo "init=sysv"; service --status-all 2>&1 | head -n 300; fi
sec firewall
if command -v ufw >/dev/null 2>&1; then echo "tool=ufw"; ufw status 2>&1 | head -n 1;
elif command -v firewall-cmd >/dev/null 2>&1; then echo "tool=firewalld"; echo "state=$(firewall-cmd --state 2>&1)"; echo "zone=$(firewall-cmd --get-default-zone 2>&1)";
elif command -v nft >/dev/null 2>&1; then echo "tool=nftables"; echo "rules=$(nft list ruleset 2>&1 | grep -c .)";
elif command -v iptables >/dev/null 2>&1; then echo "tool=iptables"; echo "rules=$(iptables -S 2>&1 | grep -c .)"; fi
sec selinux; { command -v getenforce >/dev/null 2>&1 && getenforce 2>/dev/null; } || echo '__NA__'
sec apparmor; { command -v aa-status >/dev/null 2>&1 && aa-status 2>&1 | head -n 3; } || echo '__NA__'
sec sshd; if command -v sshd >/dev/null 2>&1; then o=$(sshd -T 2>&1); printf '%s\n' "$o" | grep -iE '^(permitrootlogin|passwordauthentication|permitemptypasswords|x11forwarding|port|protocol) ' || printf '%s\n' "$o" | head -n 3; else echo '__NA__'; fi
sec users; getent passwd 2>/dev/null | awk -F: '$3>=1000 && $3<65534 {print $1":"$3":"$7}'
sec sudoers; { test -d /etc/sudoers.d && ls /etc/sudoers.d 2>/dev/null | grep -vc '^README$'; } || echo 0
sec sec_updates
if command -v apt-get >/dev/null 2>&1; then echo "manager=apt"; _u=$(apt-get -s -o Debug::NoLocking=true upgrade 2>/dev/null | grep -i '^inst.*security'); echo "count=$(printf '%s' "$_u" | grep -c .)"; printf '%s\n' "$_u" | head -n 500 | sed -n 's/^/pkg=/p';
elif command -v dnf >/dev/null 2>&1; then echo "manager=dnf"; _u=$(dnf -q updateinfo list security 2>/dev/null); echo "count=$(printf '%s' "$_u" | grep -c .)"; printf '%s\n' "$_u" | head -n 500 | sed -n 's/^/pkg=/p';
elif command -v yum >/dev/null 2>&1; then echo "manager=yum"; _u=$(yum -q updateinfo list security 2>/dev/null); echo "count=$(printf '%s' "$_u" | grep -c .)"; printf '%s\n' "$_u" | head -n 500 | sed -n 's/^/pkg=/p'; fi
sec virt; { command -v systemd-detect-virt >/dev/null 2>&1 && systemd-detect-virt 2>/dev/null; } || echo '__NA__'
sec docker; if command -v docker >/dev/null 2>&1; then echo "present=1"; echo "running=$(docker ps -q 2>&1 | grep -c .)"; else echo "present=0"; fi
sec podman; if command -v podman >/dev/null 2>&1; then echo "present=1"; echo "running=$(podman ps -q 2>&1 | grep -c .)"; else echo "present=0"; fi
sec scheduled_tasks; { echo "cron_d_entries=$(ls -1 /etc/cron.d 2>/dev/null | wc -l | tr -d ' ')"; echo "periodic_scripts=$(ls -1 /etc/cron.hourly /etc/cron.daily /etc/cron.weekly /etc/cron.monthly 2>/dev/null | grep -c .)"; echo "user_crontabs=$(ls -1 /var/spool/cron/crontabs 2>/dev/null | wc -l | tr -d ' ')"; echo "systemd_timers=$(systemctl list-timers --all 2>/dev/null | grep -c '.timer')"; } || echo '__NA__'
sec shares; { echo "nfs_exports=$(exportfs 2>/dev/null | grep -c /)"; echo "smb_shares=$(grep -c '^\\[' /etc/samba/smb.conf 2>/dev/null || echo 0)"; } || echo '__NA__'
sec end
"""


# macOS deep probe — runs locally as root via the agent (LaunchDaemon). Uses the
# same @@SEC:name@@ fence format as the Linux probe; parsed by _parse_deep_mac.
# All fields are best-effort (|| __NA__), so a tool that is absent just yields a
# "not collected" card rather than failing the report.
_MAC_DEEP_SH = r"""
sec(){ printf '@@SEC:%s@@\n' "$1"; }
sec identity
echo "hostname=$(scutil --get ComputerName 2>/dev/null || hostname 2>/dev/null)"
echo "fqdn=$(hostname -f 2>/dev/null)"
echo "kernel=$(uname -r 2>/dev/null)"
echo "arch=$(uname -m 2>/dev/null)"
echo "os_name=$(sw_vers -productName 2>/dev/null)"
echo "os_version=$(sw_vers -productVersion 2>/dev/null)"
echo "os_build=$(sw_vers -buildVersion 2>/dev/null)"
echo "manufacturer=Apple Inc."
echo "model=$(sysctl -n hw.model 2>/dev/null)"
echo "serial=$(ioreg -rd1 -c IOPlatformExpertDevice 2>/dev/null | awk -F'"' '/IOPlatformSerialNumber/{print $4; exit}')"
echo "boot_rom=$(system_profiler SPHardwareDataType 2>/dev/null | awk -F': ' '/Boot ROM|System Firmware/{gsub(/^ +/,"",$2); print $2; exit}')"
echo "uptime_seconds=$(sysctl -n kern.boottime 2>/dev/null | sed -n 's/.*sec = \([0-9]*\).*/\1/p' | awk -v n="$(date +%s)" '{print n-$1}')"
sec cpu
echo "model=$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
echo "physical_cores=$(sysctl -n hw.physicalcpu 2>/dev/null)"
echo "logical_processors=$(sysctl -n hw.logicalcpu 2>/dev/null)"
echo "arch=$(uname -m 2>/dev/null)"
sec memory
echo "total_bytes=$(sysctl -n hw.memsize 2>/dev/null)"
system_profiler SPMemoryDataType 2>/dev/null
sec gpu
system_profiler SPDisplaysDataType 2>/dev/null | awk -F': ' '/Chipset Model/{gsub(/^ +/,"",$2); print $2}'
sec storage
system_profiler SPNVMeDataType SPSerialATADataType 2>/dev/null | awk -F': ' '/(Capacity|Model|Medium Type):/{gsub(/^ +/,"",$1); gsub(/^ +/,"",$2); print $1"\t"$2}'
sec network
ifconfig 2>/dev/null
sec packages
pkgutil --pkgs 2>/dev/null
sec services
launchctl list 2>/dev/null | awk 'NR>1 && $3!="" {print $3}'
sec firewall
echo "state=$(/usr/libexec/ApplicationFirewall/socketfilterfw --getglobalstate 2>/dev/null | sed 's/.*= //; s/\.$//')"
sec filevault
echo "status=$(fdesetup status 2>/dev/null | head -1)"
sec sip
echo "status=$(csrutil status 2>/dev/null | sed 's/.*: //; s/\.$//')"
sec gatekeeper
echo "status=$(spctl --status 2>/dev/null)"
sec scheduled_tasks
echo "launch_daemons=$(ls /Library/LaunchDaemons 2>/dev/null | wc -l | tr -d ' ')"
echo "launch_agents=$(ls /Library/LaunchAgents 2>/dev/null | wc -l | tr -d ' ')"
echo "user_cron=$(crontab -l 2>/dev/null | grep -vcE '^[[:space:]]*#|^[[:space:]]*$')"
sec shares
echo "shared_folders=$(sharing -l 2>/dev/null | grep -c 'name:')"
sec end
"""


def _deep_section(entry: Any) -> dict:
    """Wrap one PowerShell `S {}` result ({data, error}) as a status section."""
    if not isinstance(entry, dict):
        return discovered(entry) if entry else section(UNAVAILABLE, entry)
    err = entry.get("error")
    data = entry.get("data")
    if err:
        return section(classify_error(Exception(str(err))), None, note=str(err)[:200])
    if data is None or (isinstance(data, (list, dict, str)) and len(data) == 0):
        return section(UNAVAILABLE, data)
    return discovered(data)


def _parse_deep_windows(stdout: str) -> dict[str, dict]:
    """Parse the Windows deep probe JSON into {section: {status,data,note?}}."""
    out = (stdout or "").strip()
    if not out:
        return {}
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: _deep_section(v) for k, v in data.items()}


# The deep script exceeds Windows' command-line limit once WinRM base64-encodes
# it for `powershell -EncodedCommand` (~8 KB cap → rc=1 "The command line is too
# long", which silently killed the ENTIRE deep collect — no CPU model, no GPU).
# Split it at the top-level `$out.<name> = S {}` boundaries and run it in bounded
# batches that each re-use the shared S{} wrapper + $out map, then merge.
_DEEP_HEADER_RE = re.compile(r'(?m)^\$out\.\w+ = S \{')
_DEEP_FOOTER = "$out | ConvertTo-Json -Depth 8 -Compress"


def _split_win_deep_sections() -> tuple[str, list[str]]:
    """(header, [section_block, ...]) from the monolithic deep script. Each block
    is a full `$out.NAME = S { ... }` chunk; the header defines S{} + $out; the
    ConvertTo-Json footer is dropped (each batch re-adds its own)."""
    body = _WIN_DEEP_PS
    m = _DEEP_HEADER_RE.search(body)
    if not m:
        return body, []
    header = body[:m.start()].strip()
    rest = body[m.start():]
    fi = rest.rfind(_DEEP_FOOTER)
    if fi != -1:
        rest = rest[:fi]
    starts = [mm.start() for mm in _DEEP_HEADER_RE.finditer(rest)]
    return header, [rest[s:(starts[i + 1] if i + 1 < len(starts) else len(rest))].strip()
                    for i, s in enumerate(starts)]


def _win_deep_batches(max_chars: int = 2400, only: tuple = ()) -> list[str]:
    """Group deep sections into scripts small enough to survive WinRM's base64
    command-line limit (~8 KB → ~2.4 KB of source once UTF-16LE + base64).
    `only`: just these sections."""
    header, blocks = _split_win_deep_sections()
    if only:
        blocks = [b for b in blocks if b.startswith(tuple(f"$out.{n} = " for n in only))]
    if not blocks:
        return [_WIN_DEEP_PS]
    base = len(header) + len(_DEEP_FOOTER) + 4
    batches: list[list[str]] = []
    cur: list[str] = []
    cur_len = base
    for b in blocks:
        if cur and cur_len + len(b) + 2 > max_chars:
            batches.append(cur)
            cur, cur_len = [], base
        cur.append(b)
        cur_len += len(b) + 2
    if cur:
        batches.append(cur)
    return [header + "\n\n" + "\n\n".join(batch) + "\n" + _DEEP_FOOTER for batch in batches]


def collect_windows_deep(credentials: dict, timeout: int = 120, only: tuple = ()) -> dict[str, dict]:
    """Run the deep Windows inventory probe over WinRM and return status-wrapped
    sections for asset.platform_properties. Never raises for a partial/denied
    section (those degrade to tagged-empty sections); only a hard connect/auth
    failure propagates as RuntimeError."""
    if not WINRM_AVAILABLE:
        return {}
    endpoint = credentials.get("winrm_endpoint")
    username = credentials.get("winrm_username")
    password = credentials.get("winrm_password")
    if not endpoint or not username or not password:
        return {}
    session = winrm.Session(
        endpoint,
        auth=(username, password),
        transport=(credentials.get("winrm_transport") or "ntlm").lower(),
        server_cert_validation=(credentials.get("winrm_server_cert_validation") or "validate").lower(),
        ca_trust_path=credentials.get("winrm_ca_trust_path"),
        read_timeout_sec=timeout + 10,
        operation_timeout_sec=timeout,
    )
    # Run the deep probe in bounded batches (each under the WinRM command-line
    # limit) and merge the section fragments. A batch that fails is recorded but
    # never discards the batches that succeeded.
    merged: dict[str, dict] = {}
    errors: list[str] = []
    for script in _win_deep_batches(only=only):
        r = session.run_ps(script)
        out = (r.std_out or b"").decode("utf-8", errors="replace")
        frag = _parse_deep_windows(out)
        if frag:
            merged.update(frag)
            continue
        rc = int(r.status_code) if r.status_code is not None else -1
        err = (r.std_err or b"").decode("utf-8", errors="replace").strip()
        errors.append(f"rc={rc}: {err[:120]}" if err else f"rc={rc}: no output ({len(out)}b)")
    if merged:
        # Some sections landed. If any batch failed, leave a visible note so the
        # gap is explained rather than silent — but keep everything we did get.
        if errors:
            merged.setdefault("collection_status",
                              section(ERROR, None, note=("partial: " + "; ".join(errors))[:280]))
        return merged
    # Nothing parsed across all batches. Do NOT return {} — surface WHY so the
    # deep card explains itself instead of rendering blank.
    note = ("; ".join(errors) or "deep probe returned no parseable output")[:280]
    return {"collection_status": section(ERROR, None, note=note)}


# ── WMI twin of the deep probe's SECURITY sections ──────────────────────────
# A WMI-only host (WinRM off) has no shell to run _WIN_DEEP_PS, but Defender,
# SecurityCenter2 and the service list are plain WMI classes. Same {status,data}
# shape, so summarize_posture reads a WMI host exactly like a WinRM one.
# ponytail: security sections only — port the rest of _WIN_DEEP_PS (cpu/memory/
# disks/…) over WMI when a WMI host's deep card needs them.

# Same product → service map as `$known` in _WIN_DEEP_PS (a test keeps them in sync).
_EDR_SERVICES = {
    "CrowdStrike Falcon": "CSFalconService", "SentinelOne": "SentinelAgent",
    "VMware Carbon Black": "CbDefense", "Microsoft Defender for Endpoint": "Sense",
    "Palo Alto Cortex XDR": "cyserver", "Cylance": "CylanceSvc",
    "Sophos Intercept X": "Sophos MCS Agent", "Trend Micro Apex One": "ntrtscan",
    "Elastic Defend": "ElasticEndpoint", "Tanium": "Tanium Client",
    "Cybereason": "CybereasonActiveProbe",
}


def _wmi_bool(v: Any) -> bool:
    # impacket decodes CIM booleans as the STRINGS 'True'/'False' — bool('False') is True.
    return str(v).lower() == "true"


def _wmi_security_sections(q) -> dict[str, dict]:
    """`defender` + `security_products` exactly as _WIN_DEEP_PS shapes them, from
    WMI rows. `q(namespace, wql) -> [row]` does the I/O and raises on failure."""
    def defender() -> dict:
        m = q("root/Microsoft/Windows/Defender",
              "SELECT AntivirusEnabled,RealTimeProtectionEnabled,AntispywareEnabled,IsTamperProtected,"
              "AMEngineVersion,AntivirusSignatureVersion,AntivirusSignatureAge FROM MSFT_MpComputerStatus")[0]
        if str(m.get("AMEngineVersion") or "") in ("", "0.0.0.0"):
            raise RuntimeError("Defender status unreadable (blank MSFT_MpComputerStatus)")
        return {
            "antivirus_enabled": _wmi_bool(m.get("AntivirusEnabled")),
            "realtime_protection": _wmi_bool(m.get("RealTimeProtectionEnabled")),
            "antispyware_enabled": _wmi_bool(m.get("AntispywareEnabled")),
            "tamper_protected": _wmi_bool(m.get("IsTamperProtected")),
            "engine_version": str(m.get("AMEngineVersion") or ""),
            "signature_version": str(m.get("AntivirusSignatureVersion") or ""),
            "signature_age_days": int(m.get("AntivirusSignatureAge") or 0),
        }

    def rows(namespace: str, wql: str) -> list:
        # The PS probe reads these with SilentlyContinue: SecurityCenter2 doesn't
        # exist on Windows Server, and an unreadable service list means "none seen".
        try:
            return q(namespace, wql)
        except Exception:  # noqa: BLE001
            return []

    def security_products() -> dict:
        av = []
        for r in rows("root/SecurityCenter2", "SELECT displayName,productState FROM AntiVirusProduct"):
            st = int(r.get("productState") or 0)
            av.append({"name": str(r.get("displayName") or ""), "enabled": bool(st & 0x1000),
                       "up_to_date": not (st & 0x10), "state_hex": f"0x{st:X}"})
        product = {svc.lower(): p for p, svc in _EDR_SERVICES.items()}
        where = " OR ".join(f"Name='{svc}'" for svc in _EDR_SERVICES.values())
        edr = []
        for r in rows("root/cimv2", f"SELECT Name,State FROM Win32_Service WHERE {where}"):
            name, state = str(r.get("Name") or ""), str(r.get("State") or "")
            edr.append({"product": product.get(name.lower(), name), "type": "EDR/XDR", "service": name,
                        "status": state, "running": state == "Running"})
        return {"antivirus": av, "edr_xdr": edr, "edr_present": any(e["running"] for e in edr)}

    return {"defender": collect_section(defender), "security_products": collect_section(security_products)}


def collect_windows_wmi_deep(credentials: dict) -> dict[str, dict]:
    """The security sections of collect_windows_deep over WMI/DCOM, for a host
    where WinRM is off. Connects exactly like collect_windows_wmi (same
    smoke-test caveat); an unreadable section degrades to a tagged status, a
    failed connect raises."""
    from impacket.dcerpc.v5.dcomrt import DCOMConnection
    from impacket.dcerpc.v5.dcom import wmi
    from impacket.dcerpc.v5.dcom.wmi import CLSID_WbemLevel1Login, IID_IWbemLevel1Login
    from impacket.dcerpc.v5.dtypes import NULL

    dcom = DCOMConnection(credentials.get("wmi_host"), credentials.get("wmi_username"),
                          credentials.get("wmi_password"), credentials.get("wmi_domain") or "",
                          "", "", None, oxidResolver=True)
    try:
        login = wmi.IWbemLevel1Login(dcom.CoCreateInstanceEx(CLSID_WbemLevel1Login, IID_IWbemLevel1Login))

        def q(namespace: str, wql: str) -> list[dict[str, Any]]:
            it = login.NTLMLogin(f"//./{namespace}", NULL, NULL).ExecQuery(wql)
            rows: list[dict[str, Any]] = []
            while True:
                try:
                    obj = it.Next(0xffffffff, 1)[0]
                except Exception:  # noqa: BLE001 — S_FALSE marks the end of the results
                    return rows
                props = obj.getProperties()
                rows.append({k: props[k].get("value") for k in props})

        return _wmi_security_sections(q)
    finally:
        dcom.disconnect()


# ── Linux deep-probe parsing ────────────────────────────────────────────────
_PERM_HINTS = ("permission denied", "must be root", "operation not permitted",
               "/dev/mem", "are you root", "access denied", "not permitted",
               "no hostkeys available")   # `sshd -T` as a non-root login
_SSHD_KEYS = ("permitrootlogin", "passwordauthentication", "permitemptypasswords", "x11forwarding", "port", "protocol")
_LSBLK_KV_RE = re.compile(r'(\w+)="([^"]*)"')


def _split_sections(text: str) -> dict[str, str]:
    """Split the fenced probe output into {section_name: raw_body}."""
    out: dict[str, str] = {}
    parts = re.split(r'@@SEC:([a-z_]+)@@\n?', text or "")
    # parts = [pre, name1, body1, name2, body2, ...]
    for i in range(1, len(parts) - 1, 2):
        out[parts[i]] = parts[i + 1]
    return out


def _kv_block(body: str) -> dict[str, str]:
    kv: dict[str, str] = {}
    for line in (body or "").splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip():
            kv[k.strip()] = v.strip()
    return kv


_APT_INST = re.compile(r"^Inst\s+(\S+)\s+(?:\[([^\]]*)\]\s+)?\((\S+)\s+([^\[)]*)")


def _pending_security_packages(manager: str, body: str) -> list[dict]:
    """The `pkg=` lines of the sec_updates section: one pending security update each.
    apt: `Inst openssl [3.0.2-0ubuntu1.10] (3.0.2-0ubuntu1.12 Ubuntu:22.04/jammy-security [amd64])`.
    dnf/yum: `RHSA-2024:1234 Important/Sec. openssl-1:3.0.7-27.el9.x86_64`."""
    out: list[dict] = []
    for line in (body or "").splitlines():
        if not line.startswith("pkg="):
            continue
        raw = line[4:].strip()
        if manager == "apt":
            m = _APT_INST.match(raw)
            if m:
                out.append({"name": m.group(1), "installed": m.group(2) or None,
                            "available": m.group(3), "source": m.group(4).strip() or None})
        else:
            parts = raw.split()
            if len(parts) >= 3:
                out.append({"name": parts[2], "advisory": parts[0], "severity": parts[1].split("/")[0]})
    return out


def _lin_wrap(body: str, parsed: Any, *, empty: str = UNAVAILABLE, note: Optional[str] = None) -> dict:
    """Status-wrap a parsed Linux section: permission_denied if the raw output
    carries a privilege error, not_supported for an __NA__ sentinel, else the
    parsed data (or `empty` when nothing came back)."""
    low = (body or "").lower()
    if any(h in low for h in _PERM_HINTS):
        return section(PERMISSION_DENIED, parsed or None, note="requires elevated privileges")
    if "__na__" in low and not parsed:
        return section(NOT_SUPPORTED, None, note="tool not present on host")
    if not parsed:
        return section(empty, parsed, note=note)
    return discovered(parsed, note=note)


def _parse_deep_linux(stdout: str) -> dict[str, dict]:
    """Turn the fenced, distro-aware Linux probe output into status sections."""
    sec_map = _split_sections(stdout)
    result: dict[str, dict] = {}

    # identity + os (merged from os_release + identity blocks)
    osr = _kv_block(sec_map.get("os_release", "").replace('"', ""))
    idn = _kv_block(sec_map.get("identity", ""))
    identity = {
        "hostname": idn.get("hostname"),
        "fqdn": idn.get("fqdn"),
        "distribution": osr.get("PRETTY_NAME") or osr.get("NAME"),
        "distro_id": osr.get("ID"),
        "distro_version": osr.get("VERSION_ID"),
        "kernel": idn.get("kernel"),
        "architecture": idn.get("arch"),
        "manufacturer": idn.get("manufacturer"),
        "model": idn.get("model"),
        "serial": idn.get("serial"),
        "bios_vendor": idn.get("bios_vendor"),
        "bios_version": idn.get("bios_version"),
        "bios_date": idn.get("bios_date"),
        "boot_time": idn.get("boot_time"),
    }
    try:
        secs = int(idn.get("uptime_seconds") or 0)
        if secs > 0:
            identity["uptime_hours"] = secs // 3600
    except ValueError:
        pass
    identity = {k: v for k, v in identity.items() if v}
    result["identity"] = _lin_wrap(sec_map.get("identity", ""), identity)

    # cpu (lscpu key: value)
    cpu_kv: dict[str, str] = {}
    for line in sec_map.get("cpu", "").splitlines():
        k, sep, v = line.partition(":")
        if sep:
            cpu_kv[k.strip()] = v.strip()
    cpu = {
        "vendor": cpu_kv.get("Vendor ID"),
        "model": cpu_kv.get("Model name"),
        "architecture": cpu_kv.get("Architecture"),
        "cpus": cpu_kv.get("CPU(s)"),
        "threads_per_core": cpu_kv.get("Thread(s) per core"),
        "cores_per_socket": cpu_kv.get("Core(s) per socket"),
        "sockets": cpu_kv.get("Socket(s)"),
        "max_mhz": cpu_kv.get("CPU max MHz"),
    }
    cpu = {k: v for k, v in cpu.items() if v}
    result["cpu"] = _lin_wrap(sec_map.get("cpu", ""), cpu)

    # memory (dmidecode -t memory → per-DIMM). Needs root → permission_denied.
    mem_body = sec_map.get("memory", "")
    dimms = []
    cur: dict[str, str] = {}
    for line in mem_body.splitlines():
        s = line.strip()
        if s == "Memory Device":
            if cur:
                dimms.append(cur)
            cur = {}
        elif ":" in s and cur is not None:
            k, _, v = s.partition(":")
            k = k.strip(); v = v.strip()
            if k in ("Size", "Locator", "Speed", "Manufacturer", "Serial Number",
                     "Part Number", "Type"):
                cur[k] = v
    if cur:
        dimms.append(cur)
    dimms = [
        {"slot": d.get("Locator"), "size": d.get("Size"), "speed": d.get("Speed"),
         "manufacturer": d.get("Manufacturer"), "serial": d.get("Serial Number"),
         "part_number": d.get("Part Number"), "type": d.get("Type")}
        for d in dimms if (d.get("Size") and "No Module" not in d.get("Size", ""))
    ]
    # Wrap as {total_gb, dimms} — the shape the telemetry card and the SBP/Assets
    # reports expect. Storing the bare DIMM list left the Memory card blank.
    _total_gb = 0
    for d in dimms:
        m = re.match(r"\s*(\d+)\s*GB", str(d.get("size") or ""), re.I)
        if m:
            _total_gb += int(m.group(1))
    mem_data = {"total_gb": _total_gb or None, "dimms": dimms} if dimms else None
    result["memory"] = _lin_wrap(mem_body, mem_data)

    # gpu (lspci VGA lines)
    gpus = []
    for line in sec_map.get("gpu", "").splitlines():
        line = line.strip()
        if not line or line == "__NA__":
            continue
        # "00:02.0 VGA compatible controller: Intel Corporation ..."
        desc = line.split(":", 2)[-1].strip() if line.count(":") >= 2 else line
        gpus.append({"description": desc})
    result["gpu"] = _lin_wrap(sec_map.get("gpu", ""), gpus)

    # firmware (BIOS) — surfaced from the DMI bios_* fields collected in identity,
    # so the Firmware card renders real data instead of "not collected".
    _bios = {
        k2: idn.get(k1)
        for k1, k2 in (("bios_vendor", "vendor"), ("bios_version", "version"), ("bios_date", "date"))
        if idn.get(k1)
    }
    result["firmware"] = _lin_wrap(
        sec_map.get("identity", ""), {"bios": _bios} if _bios else None,
    )

    # storage disks (lsblk -P key=val pairs) + mounts (df -PT)
    disks = []
    for line in sec_map.get("storage_disks", "").splitlines():
        kv = dict(_LSBLK_KV_RE.findall(line))
        _name = kv.get("NAME") or ""
        # Skip virtual / non-storage block devices: snap loopbacks (loopN),
        # ramdisks (ramN), optical (srN), floppy (fdN). They aren't real disks
        # and otherwise flood "Physical Disks" with meaningless boxes.
        if _name and not _name.lower().startswith(("loop", "ram", "sr", "fd")):
            disks.append({
                "name": _name, "model": kv.get("MODEL"),
                "serial": kv.get("SERIAL"), "size": kv.get("SIZE"),
                "media_type": "HDD" if kv.get("ROTA") == "1" else "SSD",
                "interface": kv.get("TRAN"),
            })
    mounts = []
    m_lines = sec_map.get("storage_mounts", "").splitlines()
    for line in m_lines[1:] if m_lines else []:
        parts = line.split()
        if len(parts) >= 7:
            mounts.append({
                "filesystem": parts[0], "type": parts[1], "size": parts[2],
                "used": parts[3], "available": parts[4], "use_pct": parts[5],
                "mount": parts[6],
            })
    result["storage"] = _lin_wrap(
        sec_map.get("storage_disks", ""),
        ({"physical_disks": disks, "mounts": mounts} if (disks or mounts) else None),
    )

    # LVM + RAID
    lvm_body = sec_map.get("lvm", "")
    result["lvm"] = _lin_wrap(lvm_body, (lvm_body.strip() if "__NA__" not in lvm_body else None))
    raid_body = sec_map.get("raid", "")
    result["raid"] = _lin_wrap(
        raid_body, (raid_body.strip() if raid_body.strip() and "__NA__" not in raid_body else None),
        empty=NOT_APPLICABLE)

    # network — merge ip link (mac/state) with ip addr (v4/v6) by interface
    ifaces: dict[str, dict] = {}
    for line in sec_map.get("net_link", "").splitlines():
        # "2: eth0: <BROADCAST,...> mtu ... state UP ... link/ether aa:bb:.. brd .."
        m = re.match(r'\d+:\s+([^:@]+)[:@]', line)
        if not m:
            continue
        name = m.group(1).strip()
        mac_m = re.search(r'link/\w+\s+([0-9a-f:]{17})', line)
        st_m = re.search(r'state (\w+)', line)
        ifaces[name] = {"name": name, "mac": mac_m.group(1) if mac_m else None,
                        "state": st_m.group(1) if st_m else None, "ipv4": [], "ipv6": []}
    for line in sec_map.get("net_addr", "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        name = parts[1]
        fam = parts[2]
        addr = parts[3]
        rec = ifaces.setdefault(name, {"name": name, "mac": None, "state": None,
                                       "ipv4": [], "ipv6": []})
        if fam == "inet":
            rec["ipv4"].append(addr)
        elif fam == "inet6":
            rec["ipv6"].append(addr)
    routes = [l.strip() for l in sec_map.get("net_route", "").splitlines() if l.strip()]
    gateway = None
    for r in routes:
        if r.startswith("default"):
            gm = re.search(r'via (\S+)', r)
            gateway = gm.group(1) if gm else None
            break
    dns = [l.strip() for l in sec_map.get("dns", "").splitlines() if l.strip()]
    net_data = {"interfaces": list(ifaces.values()), "gateway": gateway, "dns": dns} if ifaces else None
    result["network"] = _lin_wrap(sec_map.get("net_addr", ""), net_data)

    # package manager (software list handled by the summary path; record manager+count)
    pkg = _kv_block(sec_map.get("pkg", ""))
    pkg_data = None
    if pkg.get("manager"):
        pkg_data = {"package_manager": pkg.get("manager")}
        try:
            pkg_data["installed_count"] = int(pkg.get("count") or 0)
        except ValueError:
            pass
    result["packages"] = _lin_wrap(sec_map.get("pkg", ""), pkg_data)

    # services (init detection + running units)
    svc_body = sec_map.get("services", "")
    init = None
    services = []
    for line in svc_body.splitlines():
        if line.startswith("init="):
            init = line.split("=", 1)[1].strip()
            continue
        name, _, state = line.partition("\t")
        name = name.strip()
        if name:
            services.append({"name": name, "state": (state.strip() or "running")})
    svc_data = {"init_system": init, "services": services} if (init or services) else None
    result["services"] = _lin_wrap(svc_body, svc_data)

    # security sub-sections
    fw = _kv_block(sec_map.get("firewall", ""))
    fw_extra = sec_map.get("firewall", "")
    fw_data = None
    if fw.get("tool"):
        fw_data = {k: v for k, v in fw.items()}
        # ufw prints "Status: active" as a bare line, capture it
        for line in fw_extra.splitlines():
            if line.lower().startswith("status:"):
                fw_data["status"] = line.split(":", 1)[1].strip()
    result["firewall"] = _lin_wrap(fw_extra, fw_data)

    selinux_body = sec_map.get("selinux", "").strip()
    result["selinux"] = _lin_wrap(
        sec_map.get("selinux", ""),
        ({"mode": selinux_body} if selinux_body and selinux_body != "__NA__" else None))

    aa_body = sec_map.get("apparmor", "")
    result["apparmor"] = _lin_wrap(
        aa_body, (aa_body.strip() if aa_body.strip() and "__NA__" not in aa_body else None))

    sshd_body = sec_map.get("sshd", "")
    sshd_data: Optional[dict] = None
    if sshd_body.strip() and "__NA__" not in sshd_body:
        parsed_sshd: dict[str, str] = {}
        for line in sshd_body.splitlines():
            k, _, v = line.strip().partition(" ")
            if k.lower() in _SSHD_KEYS:   # never an error line ("no hostkeys available") as a setting
                parsed_sshd[k.lower()] = v.strip()
        sshd_data = parsed_sshd or None
    result["ssh_config"] = _lin_wrap(sshd_body, sshd_data)

    users = []
    for line in sec_map.get("users", "").splitlines():
        parts = line.strip().split(":")
        if len(parts) >= 3 and parts[0]:
            users.append({"name": parts[0], "uid": parts[1], "shell": parts[2]})
    result["users"] = _lin_wrap(sec_map.get("users", ""), users)

    sudoers_body = sec_map.get("sudoers", "").strip()
    sudoers_data = None
    try:
        sudoers_data = {"sudoers_d_files": int(sudoers_body)}
    except (ValueError, TypeError):
        sudoers_data = None
    result["sudoers"] = _lin_wrap(sec_map.get("sudoers", ""), sudoers_data)

    upd = _kv_block(sec_map.get("sec_updates", ""))
    upd_data = None
    if upd.get("manager"):
        upd_data = {"update_manager": upd.get("manager")}
        try:
            upd_data["pending_security_updates"] = int(upd.get("count") or 0)
        except ValueError:
            pass
        pkgs = _pending_security_packages(upd["manager"], sec_map.get("sec_updates", ""))
        if pkgs:
            upd_data["pending_packages"] = pkgs
    result["security_updates"] = _lin_wrap(sec_map.get("sec_updates", ""), upd_data)

    # virtualization + containers
    virt_body = sec_map.get("virt", "").strip()
    docker = _kv_block(sec_map.get("docker", ""))
    podman = _kv_block(sec_map.get("podman", ""))
    virt_data: dict[str, Any] = {}
    if virt_body and virt_body != "__NA__":
        virt_data["hypervisor"] = virt_body
    if docker.get("present") == "1":
        virt_data["docker"] = {"present": True, "running_containers": docker.get("running")}
    if podman.get("present") == "1":
        virt_data["podman"] = {"present": True, "running_containers": podman.get("running")}
    result["virtualization"] = _lin_wrap(sec_map.get("virt", ""), (virt_data or None))

    # scheduled tasks (cron + systemd timers) and network shares (NFS/SMB) —
    # summary counts so the System-tab cards show real numbers, not "not collected".
    sched = {k: v for k, v in _kv_block(sec_map.get("scheduled_tasks", "")).items() if v not in (None, "")}
    result["scheduled_tasks"] = _lin_wrap(sec_map.get("scheduled_tasks", ""), (sched or None))
    shares = {k: v for k, v in _kv_block(sec_map.get("shares", "")).items() if v not in (None, "")}
    result["shares"] = _lin_wrap(sec_map.get("shares", ""), (shares or None))

    return result


def _parse_deep_mac(stdout: str) -> dict[str, dict]:
    """Turn the @@SEC@@-fenced macOS probe output into status sections, in the
    same shapes the Linux/Windows parsers use so the telemetry cards and the SBP/
    Assets reports render with no per-OS branching. Best-effort throughout."""
    sec_map = _split_sections(stdout)
    result: dict[str, dict] = {}

    idn = _kv_block(sec_map.get("identity", ""))
    ver = idn.get("os_version") or ""
    identity = {
        "hostname": idn.get("hostname"),
        "fqdn": idn.get("fqdn"),
        "distribution": " ".join(x for x in (idn.get("os_name"), ver) if x) or None,
        "distro_id": "macos",
        "distro_version": ver or None,
        "kernel": idn.get("kernel"),
        "architecture": idn.get("arch"),
        "manufacturer": idn.get("manufacturer"),
        "model": idn.get("model"),
        "serial": idn.get("serial"),
        "boot_rom": idn.get("boot_rom"),
    }
    result["identity"] = _lin_wrap(
        sec_map.get("identity", ""), {k: v for k, v in identity.items() if v},
    )

    cpu_kv = _kv_block(sec_map.get("cpu", ""))
    cpu = {
        "model": cpu_kv.get("model"),
        "logical_processors": cpu_kv.get("logical_processors"),
        "physical_cores": cpu_kv.get("physical_cores"),
        "architecture": cpu_kv.get("arch"),
    }
    result["cpu"] = _lin_wrap(sec_map.get("cpu", ""), {k: v for k, v in cpu.items() if v} or None)

    # memory: total_gb from hw.memsize (reliable); DIMMs best-effort from
    # system_profiler. Apple Silicon reports unified memory with no slots, so when
    # no "Size:" blocks are present we synthesise a single module from the total.
    mem_body = sec_map.get("memory", "")
    total_gb = None
    mt = re.search(r"total_bytes=(\d+)", mem_body)
    if mt and int(mt.group(1)) > 0:
        total_gb = round(int(mt.group(1)) / (1024 ** 3))
    dimms: list[dict] = []
    cur: dict[str, str] = {}
    for line in mem_body.splitlines():
        s = line.strip()
        if s.startswith("Size:"):
            if cur:
                dimms.append(cur)
            cur = {"size": s.split(":", 1)[1].strip()}
        elif cur and ":" in s:
            k, _, v = s.partition(":")
            kk = k.strip().lower()
            if kk in ("type", "speed", "manufacturer", "part number", "serial number"):
                cur[{"part number": "part_number", "serial number": "serial"}.get(kk, kk)] = v.strip()
    if cur:
        dimms.append(cur)
    dimms = [d for d in dimms if d.get("size") and "Empty" not in d.get("size", "")]
    if not dimms and total_gb:
        _mtype = next((l.split(":", 1)[1].strip() for l in mem_body.splitlines()
                       if l.strip().startswith("Type:")), None)
        _mfr = next((l.split(":", 1)[1].strip() for l in mem_body.splitlines()
                     if l.strip().startswith("Manufacturer:")), None)
        dimms = [{"slot": "Onboard", "size": f"{total_gb} GB", "type": _mtype, "manufacturer": _mfr}]
    mem_data = {"total_gb": total_gb, "dimms": dimms} if (total_gb or dimms) else None
    result["memory"] = _lin_wrap(mem_body, mem_data)

    gpus = [{"description": l.strip()} for l in sec_map.get("gpu", "").splitlines()
            if l.strip() and l.strip() != "__NA__"]
    result["gpu"] = _lin_wrap(sec_map.get("gpu", ""), gpus or None)

    # firmware (BIOS/Boot ROM) so the Firmware card renders.
    _bios = {"version": idn.get("boot_rom")} if idn.get("boot_rom") else None
    result["firmware"] = _lin_wrap(
        sec_map.get("identity", ""), {"bios": _bios} if _bios else None,
    )

    # storage: tab-separated "Label\tValue" lines (Capacity / Model / Medium Type).
    disks: list[dict] = []
    cur_d: dict[str, str] = {}
    for line in sec_map.get("storage", "").splitlines():
        if "\t" not in line:
            continue
        lbl, _, val = line.partition("\t")
        lbl = lbl.strip().lower()
        if lbl == "model":
            if cur_d:
                disks.append(cur_d)
            cur_d = {"model": val.strip()}
        elif lbl == "capacity":
            cur_d["size"] = val.strip()
        elif lbl == "medium type":
            cur_d["type"] = val.strip()
    if cur_d:
        disks.append(cur_d)
    result["storage"] = _lin_wrap(
        sec_map.get("storage", ""), {"physical_disks": disks} if disks else None,
    )

    # network: ifconfig → interfaces with mac + ipv4 (same shape as Linux net).
    ifaces: list[dict] = []
    cur_if: dict[str, Any] = {}
    for line in sec_map.get("network", "").splitlines():
        if line and not line[0].isspace():
            if cur_if:
                ifaces.append(cur_if)
            cur_if = {"name": line.split(":", 1)[0].strip()}
        elif "ether " in line:
            cur_if["mac"] = line.strip().split("ether ", 1)[1].split()[0]
        elif line.strip().startswith("inet ") and "inet6" not in line:
            cur_if.setdefault("ipv4", line.strip().split("inet ", 1)[1].split()[0])
    if cur_if:
        ifaces.append(cur_if)
    ifaces = [i for i in ifaces if i.get("mac") or i.get("ipv4")]
    result["network"] = _lin_wrap(
        sec_map.get("network", ""), {"interfaces": ifaces} if ifaces else None,
    )

    pkgs = [l.strip() for l in sec_map.get("packages", "").splitlines() if l.strip()]
    result["packages"] = _lin_wrap(
        sec_map.get("packages", ""),
        {"count": len(pkgs), "manager": "pkgutil"} if pkgs else None,
    )

    svcs = [l.strip() for l in sec_map.get("services", "").splitlines() if l.strip()]
    result["services"] = _lin_wrap(
        sec_map.get("services", ""), {"count": len(svcs), "manager": "launchd"} if svcs else None,
    )

    # security: firewall + FileVault + SIP + Gatekeeper.
    fw = _kv_block(sec_map.get("firewall", "")).get("state")
    result["firewall"] = _lin_wrap(sec_map.get("firewall", ""), {"state": fw} if fw else None)
    for key in ("filevault", "sip", "gatekeeper"):
        st = _kv_block(sec_map.get(key, "")).get("status")
        result[key] = _lin_wrap(sec_map.get(key, ""), {"status": st} if st else None)

    sched = {k: v for k, v in _kv_block(sec_map.get("scheduled_tasks", "")).items() if v not in (None, "")}
    result["scheduled_tasks"] = _lin_wrap(sec_map.get("scheduled_tasks", ""), sched or None)
    shares = {k: v for k, v in _kv_block(sec_map.get("shares", "")).items() if v not in (None, "")}
    result["shares"] = _lin_wrap(sec_map.get("shares", ""), shares or None)

    return result


def collect_linux_deep(credentials: dict, timeout: int = 45) -> dict[str, dict]:
    """Run the distro-aware deep Linux probe over SSH and return status-wrapped
    sections for asset.platform_properties. Returns {} (never raises) when the
    ssh library or credentials are missing; a hard connect/auth failure
    propagates as the underlying paramiko error."""
    if not PARAMIKO_AVAILABLE:
        return {}
    host = credentials.get("ssh_host")
    user = credentials.get("ssh_username")
    password = credentials.get("ssh_password")
    pkey_pem = credentials.get("ssh_private_key")
    if not host or not user or not (password or pkey_pem):
        return {}

    client = _ssh_client(credentials, timeout)
    try:
        _in, out, _err = client.exec_command(with_sudo(_LINUX_DEEP_SH), timeout=timeout)
        stdout = out.read().decode("utf-8", errors="replace")
        stderr = _err.read().decode("utf-8", errors="replace")
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    sections = _parse_deep_linux(stdout)
    if sections:
        return sections
    # Same principle as Windows: never drop the failure silently.
    note = (stderr.strip() or "deep probe returned no parseable output")[:300]
    return {"collection_status": section(classify_error(Exception(stderr)) if stderr.strip() else ERROR, None, note=note)}


def _transport_for(connection: IntegrationConnection, asset: ITAsset) -> Optional[str]:
    """Decide which probe to run: 'windows', 'linux', or None if unsupported.
    Prefer the connection's integration_type; fall back to the asset OS."""
    itype = (connection.integration_type or "").lower()
    if itype == "windows_winrm":
        return "windows"
    if itype in ("linux_ssh", "netdev_ssh"):
        return "linux"
    fam = (asset.os_family or asset.os_normalized or "").lower()
    if fam.startswith("windows"):
        return "windows"
    if fam.startswith(("linux", "ubuntu", "debian", "rhel", "centos", "rocky",
                       "almalinux", "oraclelinux", "amazonlinux", "sles", "suse")):
        return "linux"
    return None


def resolve_connection_for_asset(
    db: Session, tenant_id: int, asset: ITAsset,
) -> Optional[IntegrationConnection]:
    """Pick the tenant's first ACTIVE connection whose integration_type fits
    this asset's OS — mirrors _resolve_connection_for_plugin's pool strategy."""
    fam = (asset.os_family or asset.os_normalized or "").lower()
    if fam.startswith("windows"):
        itype = "windows_winrm"
    elif fam.startswith(("linux", "ubuntu", "debian", "rhel", "centos", "rocky",
                         "almalinux", "oraclelinux", "amazonlinux", "sles", "suse")):
        itype = "linux_ssh"
    else:
        return None
    return (
        db.query(IntegrationConnection)
        .filter(
            IntegrationConnection.tenant_id == tenant_id,
            IntegrationConnection.integration_type == itype,
            IntegrationConnection.is_active.is_(True),
        )
        .order_by(IntegrationConnection.updated_at.desc().nullslast(),
                  IntegrationConnection.id.desc())
        .first()
    )


def name_from_hostname(asset: ITAsset, hardware: Optional[dict], placeholder: set) -> None:
    """A host named by its IP (wizard / discovery placeholder) takes the hostname the login read, as the
    agent names its asset; a name an operator typed (not the IP) is kept."""
    real = ((hardware or {}).get("host_name") or "").strip()
    if real and (asset.name or "").strip() in placeholder:
        asset.name = real


@change_source("scan")
def probe_and_store(
    db: Session, asset: ITAsset, connection: IntegrationConnection,
) -> dict[str, Any]:
    """Run the agentless inventory probe for one asset over its connection,
    enrich it, and persist to asset.detected_software_json — the same write
    the agent heartbeat performs. Returns a summary dict.

    Raises RuntimeError (with a human cause) on transport/credential failure
    so the caller can surface it; never writes a partial inventory.
    """
    transport = _transport_for(connection, asset)
    if transport is None:
        raise RuntimeError(
            f"No agentless inventory probe for integration_type "
            f"{connection.integration_type!r} / OS {asset.os_family!r}"
        )
    credentials = resolve_credentials_for_connection(connection)
    raw, hardware = collect_windows(credentials) if transport == "windows" else collect_linux(credentials)

    # Persist auto-discovered hardware specs (vCPU/RAM/disk/OEM/serial) — only
    # non-junk values survive _clean_hw, and we never overwrite with a blank.
    placeholder = {"", (asset.ip_address or "").strip()}
    for _col, _val in (hardware or {}).items():
        setattr(asset, _col, _val)
    name_from_hostname(asset, hardware, placeholder)

    enriched = enrich_inventory(db, raw)
    # Preserve promoted_asset_id links so a re-probe doesn't forget which
    # detected apps were already turned into child assets. Shared with the
    # agent heartbeat so the two collectors can't drift apart.
    asset.detected_software_json = preserve_promotions(
        asset.detected_software_json, enriched
    )
    # Derive antivirus/EDR presence + software categories from the fresh
    # inventory so the asset's Security Posture reflects what we just collected.
    try:
        from grc.modules.compliance_plugins.services.security_classifier import apply_posture
        apply_posture(asset)
    except Exception:
        logger.exception("agentless: security posture computation failed")
    db.add(asset)
    db.flush()

    promotable = sum(1 for e in enriched if e.get("benchmark_available") and not e.get("promoted_asset_id"))
    return {
        "ok": True,
        "transport": transport,
        "raw_count": len(raw),
        "hardware": hardware,
        "detected": enriched,
        "counts": {
            "total": len(enriched),
            "promotable": promotable,
            "promoted": sum(1 for e in enriched if e.get("promoted_asset_id")),
            "no_benchmark": sum(1 for e in enriched if not e.get("benchmark_available")),
        },
    }
