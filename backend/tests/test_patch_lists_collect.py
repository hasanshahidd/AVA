"""The deep probe collects every installed Windows patch and names each pending Linux security update."""
from grc.modules.compliance_plugins.services.agentless_inventory import (
    _WIN_DEEP_PS, _LINUX_DEEP_SH, _parse_deep_linux, _pending_security_packages,
)


def test_windows_probe_returns_every_hotfix_not_only_the_latest_eight():
    block = _WIN_DEEP_PS[_WIN_DEEP_PS.index("$out.windows_update"):]
    block = block[:block.index("\n}")]
    assert "installed_hotfixes = $all" in block
    assert "$recent = @($all | Select-Object -First 8)" in block


def test_linux_probe_lists_pending_security_packages_for_each_manager():
    sec = _LINUX_DEEP_SH[_LINUX_DEEP_SH.index("sec sec_updates"):]
    sec = sec[:sec.index("sec virt")]
    assert sec.count("sed -n 's/^/pkg=/p'") == 3 and sec.count("head -n 500") == 3


def test_apt_pending_lines_become_package_rows():
    body = "\n".join([
        "manager=apt", "count=2",
        "pkg=Inst libssl3 [3.0.2-0ubuntu1.10] (3.0.2-0ubuntu1.12 Ubuntu:22.04/jammy-security [amd64])",
        "pkg=Inst curl (7.81.0-1ubuntu1.16 Ubuntu:22.04/jammy-security [amd64])",
        "pkg=",
    ])
    assert _pending_security_packages("apt", body) == [
        {"name": "libssl3", "installed": "3.0.2-0ubuntu1.10", "available": "3.0.2-0ubuntu1.12", "source": "Ubuntu:22.04/jammy-security"},
        {"name": "curl", "installed": None, "available": "7.81.0-1ubuntu1.16", "source": "Ubuntu:22.04/jammy-security"},
    ]


def test_dnf_pending_lines_become_package_rows():
    body = "manager=dnf\ncount=1\npkg=RHSA-2024:1234 Important/Sec. openssl-1:3.0.7-27.el9.x86_64\n"
    assert _pending_security_packages("dnf", body) == [
        {"name": "openssl-1:3.0.7-27.el9.x86_64", "advisory": "RHSA-2024:1234", "severity": "Important"}]


def test_linux_parse_keeps_count_and_adds_the_packages():
    out = "@@SEC:sec_updates@@\nmanager=apt\ncount=1\npkg=Inst curl [7.81.0-1] (7.81.0-2 Ubuntu:22.04/jammy-security [amd64])\n"
    su = _parse_deep_linux(out)["security_updates"]["data"]
    assert su["update_manager"] == "apt" and su["pending_security_updates"] == 1
    assert [p["name"] for p in su["pending_packages"]] == ["curl"]
