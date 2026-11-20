"""SBP return: each auto-filled column says what the asset really is (Nov 20 audit of
production data). Pure logic: SimpleNamespace assets, no DB, no network."""
from types import SimpleNamespace

from grc.modules.sbp_inventory import service as S
from grc.modules.sbp_inventory import vendor_feeds as V


def A(**kw):
    base = dict(name=None, host_name=None, fqdn=None, ip_address=None, description=None,
                platform_kind=None, os_family=None, os_version=None, os_build=None,
                manufacturer=None, model=None, cpu_cores=None, memory_gb=None, storage_gb=None,
                internet_facing=False, environment=None, criticality=None, eol_date=None,
                platform_properties={}, detected_software_json=None, security_posture=None,
                origin_source=None, discovery_state=None, status=None, last_seen_source=None,
                source_system=None, confidentiality_rating=None, integrity_rating=None,
                availability_rating=None, data_classification=None, business_function=None)
    base.update(kw)
    return SimpleNamespace(**base)


UNCRED = {"surface": {
    "open_ports": [22, 80, 443],
    "banners": {"ssh_banner": "SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.20", "http_server": "nginx/1.24.0 (Ubuntu)"},
    "services": [{"port": 22, "service": "ssh", "product": "OpenSSH", "version": "9.6p1"},
                 {"port": 80, "service": "http", "product": "nginx/1.24.0 (Ubuntu)"}],
    "tls_certs": [{"port": 443, "subject_cn": "cfsb.example.com", "sans": ["cfsb.example.com"]}]}}
CAMERA = {"surface": {"open_ports": [80, 443, 554], "banners": {"http_server": "webserver"}, "device_type": "camera"}}
PRINTER = {"surface": {"open_ports": [80, 9100, 631], "device_type": "printer", "banners": {
    "snmp_sysdescr": "HP Laser MFP 131 133 135-139; V3.82.04.07     JUNE-24-2024;S/N X"}}}


def test_scanner_banner_is_never_the_application_description():
    a = A(description="nginx/1.24.0 (Ubuntu)", os_family="linux", platform_properties=UNCRED)
    desc = S._base_value("application_description", a, {})
    assert "nginx/1.24.0" not in desc and desc.startswith("nginx 1.24.0 — web server")
    assert "serves cfsb.example.com" in desc
    ssh = A(description="SSH-2.0-OpenSSH_for_Windows_9.5", os_version="Microsoft Windows 10 Pro 22H2",
            detected_software_json=[{"name": "Microsoft Office"}])
    assert S._base_value("application_description", ssh, {}).startswith("End-user workstation (Microsoft Windows 10 Pro 22H2)")
    assert S._base_value("application_description", A(description="Core banking"), {}) == "Core banking"


def test_uncredentialed_linux_host_is_described_from_the_network_scan():
    a = A(os_family="linux", platform_properties=UNCRED)
    sd = S._server_desc(a)
    assert sd.startswith("Linux (Ubuntu, from SSH banner)") and "open ports 22 (SSH), 80 (HTTP), 443 (HTTPS)" in sd
    assert "TLS certificate for cfsb.example.com" in sd
    assert S._base_value("os_with_version", a, {}) == "Linux (Ubuntu) — exact version needs a credentialed scan"
    assert S._is_web(a) == "Yes"
    assert S._base_value("web_app_server", a, {}) == "nginx 1.24.0 (web server)"
    assert "found in Ava's network scan" in S._reason_value("reason_web_app", a)


def test_cameras_and_printers_are_devices_not_servers():
    cam = A(platform_kind="camera", description="webserver", platform_properties=CAMERA)
    assert S._base_value("application_description", cam, {}).startswith("IP camera (CCTV)")
    assert S._is_web(cam) == "No" and S._is_db(cam) == "No"
    assert S._base_value("dbms_version", cam, {}) == "Not Applicable"
    assert "554 (RTSP video)" in S._server_desc(cam)
    pr = A(platform_kind="printer", platform_properties=PRINTER,
           description="HP Laser MFP 131 133 135-139; V3.82.04.07     JUNE-24-2024;S/N X")
    assert S._base_value("application_description", pr, {}) == "Network printer (HP Laser MFP 131 133 135-139)"
    assert S._server_desc(pr).startswith("HP Laser MFP 131 133 135-139 · firmware V3.82.04.07")
    assert S._base_value("os_with_version", pr, {}) == "Embedded firmware V3.82.04.07"


def test_public_ip_is_public_facing_even_without_the_flag():
    assert S._base_value("public_facing_dmz", A(ip_address="143.198.176.10"), {}) == "Yes"
    assert S._base_value("public_facing_dmz", A(ip_address="10.116.0.2"), {}) == "No"
    assert S._reason_value("reason_public_dmz", A(ip_address="143.198.176.10"))


def test_edr_no_needs_a_software_read():
    easm = A(internet_facing=True, security_posture={"has_edr": False, "software_total": 0},
             platform_properties={"external_probe": {"live": True, "server": "LiteSpeed"}})
    assert S._edr(easm) == ""
    host = A(security_posture={"has_edr": False, "software_total": 40})
    assert S._edr(host) == "No"


def test_local_syslog_is_not_siem_coverage():
    a = A(detected_software_json=[{"name": "rsyslog"}, {"name": "openssh-server"}])
    assert S._detect(a, S._SIEM_SIGS) == "No"
    assert S._detect(A(detected_software_json=[{"name": "wazuh-agent"}]), S._SIEM_SIGS) == "Yes"


def test_database_engines_deduped_and_debian_epoch_stripped():
    a = A(detected_software_json=[
        {"name": "postgresql", "version": "16+257build1.1"},
        {"name": "postgresql-16", "version": "16.15-0ubuntu0.24.04.1"},
        {"name": "redis-server", "version": "5:7.0.15-1ubuntu0.24.04.5"}])
    assert S._dbms(a) == "PostgreSQL 16; Redis 7.0"
    assert S._db_patch(a) == "PostgreSQL 16.15-0ubuntu0.24.04.1; Redis 7.0.15-1ubuntu0.24.04.5"


def test_web_package_variants_count_once():
    a = A(os_version="Ubuntu 24.04.5 LTS", detected_software_json=[{"name": "nginx"}, {"name": "nginx-common"}])
    assert S._base_value("web_app_server", a, {}) == "nginx (web server)"


def test_windows_release_named_from_the_deep_scan_build():
    a = A(os_version="Microsoft Windows 11 Pro", platform_properties={"os": {"data": {"build": "26200"}}})
    assert S._os(a) == "Microsoft Windows 11 Pro 25H2"
    assert S._msrc_product(a) == "Windows 11 Version 25H2 for x64-based Systems"
    assert S._os(A(os_family="linux")) == "Linux"
    preview = A(os_version="Microsoft Windows 11 Pro", platform_properties={"os": {"data": {"build": "26300"}}})
    assert S._os(preview) == "Microsoft Windows 11 Pro (build 26300)"


def test_internet_host_role_and_title_cleanup():
    mail = A(name="mail.example.com", internet_facing=True, platform_properties={"external_probe": {
        "live": True, "title": "Roundcube Webmail :: Welcome to Roundcube Webmail"}})
    assert S._app_desc(mail) == "Roundcube Webmail — email service for example.com"
    smtp = A(name="smtp.example.com", internet_facing=True, platform_properties={"external_probe": {
        "live": True, "server": "LiteSpeed"}})
    assert S._app_desc(smtp) == "Email (SMTP) sending service for example.com (served by LiteSpeed)"
    apex = A(name="example.com", internet_facing=True, platform_properties={"external_probe": {
        "live": True, "title": "Example - Example"}})
    assert S._app_desc(apex) == "Example — public website for example.com"


def test_distro_eol_reads_the_release_cycle(monkeypatch):
    monkeypatch.setattr(V, "_get_json", lambda url: [{"cycle": "24.04", "eol": "2029-05-31"}]
                        if url.endswith("/ubuntu.json") else None)
    assert V.distro_eol("Ubuntu 24.04.5 LTS") == "2029-05-31"
    assert V.distro_eol("Ubuntu 99.04 LTS") == ""
    assert V.distro_eol("Microsoft Windows 11 Pro") == ""


def test_hardware_facts_read_windows_and_linux_collector_shapes():
    win = A(ip_address="192.168.1.11", platform_properties={
        "cpu": {"data": {"logical_processors": 8}}, "memory": {"data": {"total_gb": 32}},
        "storage": {"data": {"physical_disks": [{"size_gb": 238}]}},
        "os": {"data": {"edition": "Microsoft Windows 11 Pro"}},
        "identity": {"data": {"serial": "5CG10780M0", "hostname": "DESKTOP-X"}},
        "network": {"data": [{"mac": "AA:BB", "ipv4": ["192.168.1.11"]}, {"mac": "CC:DD", "ipv4": []}]}})
    hw = S.hardware_facts(win)
    assert (hw["cpu_cores"], hw["memory_gb"], hw["storage_gb"]) == (8, 32, 238)
    assert hw["primary_mac"] == "AA:BB" and hw["serial_number"] == "5CG10780M0" and hw["host_name"] == "DESKTOP-X"
    lin = A(ip_address="68.183.198.54", platform_properties={
        "cpu": {"data": {"cpus": "4"}}, "memory": {"data": [{"size": "8 GB"}, {"size": "8 GB"}]},
        "storage": {"data": {"physical_disks": [{"size": "100G"}, {"size": "240G"}, {"size": "488K"}]}},
        "network": {"data": {"interfaces": [{"mac": "5e:3b", "ipv4": ["68.183.198.54/20"]}]}}})
    hw = S.hardware_facts(lin)
    assert (hw["cpu_cores"], hw["memory_gb"], hw["storage_gb"], hw["primary_mac"]) == (4, 16, 340, "5e:3b")
    own = A(cpu_cores=2, platform_properties={"cpu": {"data": {"cpus": "4"}}})
    assert S.hardware_facts(own)["cpu_cores"] == 2          # a value someone entered wins
