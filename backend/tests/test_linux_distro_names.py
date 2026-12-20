"""A Linux host gets its OWN distro's key, whether we read its os-release file or only the plain OS name."""
import pytest

from grc.modules.compliance_plugins.services.os_detector import normalise_linux


def _file(id_, name, pretty, version, like=""):
    return (f'NAME="{name}"\nVERSION="{version}"\nID={id_}\n' + (f'ID_LIKE="{like}"\n' if like else "")
            + f'VERSION_ID="{version}"\nPRETTY_NAME="{pretty}"\nBUG_REPORT_URL="https://bugzilla.redhat.com/"\n'
            'REDHAT_SUPPORT_PRODUCT="Red Hat Enterprise Linux"\n')


@pytest.mark.parametrize("id_, name, pretty, version, like, key", [
    ('"rocky"', "Rocky Linux", "Rocky Linux 8.6 (Green Obsidian)", "8.6", "rhel centos fedora", "rockylinux-8"),
    ('"rocky"', "Rocky Linux", "Rocky Linux 10.0 (Red Quartz)", "10.0", "rhel centos fedora", "rockylinux-10"),
    ('"centos"', "CentOS Stream", "CentOS Stream 9", "9", "rhel fedora", "centos-9"),
    ('"centos"', "CentOS Linux", "CentOS Linux 7 (Core)", "7", "rhel fedora", "centos-7"),
    ('"almalinux"', "AlmaLinux", "AlmaLinux 9.4 (Seafoam Ocelot)", "9.4", "rhel centos fedora", "almalinux-9"),
    ('"ol"', "Oracle Linux Server", "Oracle Linux Server 8.10", "8.10", "fedora", "oraclelinux-8"),
    ('"rhel"', "Red Hat Enterprise Linux", "Red Hat Enterprise Linux 9.4 (Plow)", "9.4", "fedora", "rhel-9"),
    ('"amzn"', "Amazon Linux", "Amazon Linux 2023.5.20240701", "2023", "fedora", "amazonlinux-2023"),
    ("ubuntu", "Ubuntu", "Ubuntu 24.04.5 LTS", "24.04", "debian", "ubuntu-24.04"),
    ("debian", "Debian GNU/Linux", "Debian GNU/Linux 12 (bookworm)", "12", "", "debian-12"),
    ('"sles"', "SLES", "SUSE Linux Enterprise Server 15 SP5", "15.5", "suse", "sles-15.5"),
    ('"sles"', "SLES", "SUSE Linux Enterprise Server 15", "15", "suse", "sles-15"),
    ('"sles"', "SLES", "SUSE Linux Enterprise Server 12 SP5", "12.5", "suse", "sles-12.5"),
    ('"amzn"', "Amazon Linux", "Amazon Linux 2", "2", "centos rhel fedora", "amazonlinux-2"),
])
def test_both_forms_give_the_hosts_own_name(id_, name, pretty, version, like, key):
    assert normalise_linux(_file(id_, name, pretty, version, like)) == key
    assert normalise_linux(pretty) == key


@pytest.mark.parametrize("id_, name, pretty, version, like, key, plain", [
    ("fedora", "Fedora Linux", "Fedora Linux 40 (Server Edition)", "40", "", "fedora-40", "fedora"),
    ('"opensuse-leap"', "openSUSE Leap", "openSUSE Leap 15.6", "15.6", "suse opensuse", "opensuse-15.6", "opensuse"),
])
def test_a_plain_name_without_a_readable_version_keeps_the_family(id_, name, pretty, version, like, key, plain):
    assert normalise_linux(_file(id_, name, pretty, version, like)) == key
    assert normalise_linux(pretty) == plain


@pytest.mark.parametrize("id_, name, version, like, key", [
    ('"cloudlinux"', "CloudLinux", "8.10", "rhel fedora centos", "rhel-8"),
    ("pop", "Pop!_OS", "22.04", "ubuntu debian", "ubuntu-22.04"),
    ("linuxmint", "Linux Mint", "22", "ubuntu debian", "ubuntu"),
])
def test_a_distro_we_have_no_name_for_still_counts_as_the_one_it_is_built_from(id_, name, version, like, key):
    assert normalise_linux(_file(id_, name, name, version, like)) == key


def test_raspbian_still_counts_as_debian():
    assert normalise_linux('PRETTY_NAME="Raspbian GNU/Linux 12 (bookworm)"\nNAME="Raspbian GNU/Linux"\nVERSION_ID="12"\n'
                           'ID=raspbian\nID_LIKE=debian\n') == "debian-12"
