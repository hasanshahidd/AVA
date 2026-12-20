"""Hosts of systems built from Red Hat are really checked with Red Hat's CIS content; a Red Hat host gets the original."""
import os

import pytest

from grc.modules.compliance_plugins.runners import oscap_runner, scap_content as sc

RULE = "xccdf_org.ssgproject.content_rule_"
OS_LINES = ('      <xccdf-1.2:platform idref="cpe:/o:redhat:enterprise_linux:8.0"/>\n'
            '      <xccdf-1.2:platform idref="cpe:/o:redhat:enterprise_linux:8"/>\n')
CONTENT = f'''<ds:data-stream-collection>
    <cpe-lang:platform id="machine"/>
    <xccdf-1.2:Benchmark id="b">
      <xccdf-1.2:front-matter/>
{OS_LINES}      <xccdf-1.2:version>1</xccdf-1.2:version>
      <xccdf-1.2:Profile id="p"/>
      <xccdf-1.2:Rule id="{RULE}aide_installed">
        <xccdf-1.2:rationale>x</xccdf-1.2:rationale>
        <xccdf-1.2:platform idref="#machine"/>
        <xccdf-1.2:check/>
      </xccdf-1.2:Rule>
      <xccdf-1.2:Rule id="{RULE}ensure_redhat_gpgkey_installed">
        <xccdf-1.2:rationale>x</xccdf-1.2:rationale>
        <xccdf-1.2:check/>
      </xccdf-1.2:Rule>
    </xccdf-1.2:Benchmark>
</ds:data-stream-collection>
'''.encode()


@pytest.fixture
def stored(tmp_path):
    path = tmp_path / "ssg-rhel8-ds.xml"
    path.write_bytes(CONTENT)
    return str(path)


@pytest.mark.parametrize("os_key", ["rhel-8", "rhel-8.6", "ubuntu-24.04", "", None, "rockylinux-9", "centos-7",
                                    "centos-8", "oraclelinux-8"])
def test_any_other_host_gets_the_stored_file_itself(stored, os_key):
    assert sc.path_for_host(stored, os_key) == stored


def test_systems_that_pass_the_condition_keep_the_stored_file(tmp_path):
    for name, os_key in (("ssg-almalinux9-ds.xml", "almalinux-9"), ("ssg-rhel10-ds.xml", "oraclelinux-10")):
        (tmp_path / name).write_bytes(CONTENT)
        assert sc.path_for_host(str(tmp_path / name), os_key) == str(tmp_path / name)


@pytest.mark.parametrize("os_key", ["rockylinux-8", "almalinux-8", "centos-9", "oraclelinux-9", "almalinux-10"])
def test_a_rebuild_loses_only_the_condition_on_the_whole_benchmark(tmp_path, os_key):
    stored = str(tmp_path / f"ssg-rhel{os_key.split('-')[1]}-ds.xml")
    with open(stored, "wb") as f:
        f.write(CONTENT)
    path = sc.path_for_host(stored, os_key)
    assert path != stored and os.path.basename(path) == os.path.basename(stored)
    copy, lines = open(path, "rb").read(), OS_LINES.encode()
    key_rule_off = os_key.startswith(("rocky", "alma"))
    # the only other difference: on Rocky and Alma the condition now stands on the rule for Red Hat's own key
    without = CONTENT.replace(lines, b"")
    assert copy == (without.replace(b'gpgkey_installed">\n        <xccdf-1.2:rationale>x</xccdf-1.2:rationale>',
                                    b'gpgkey_installed">\n        <xccdf-1.2:rationale>x</xccdf-1.2:rationale>\n'
                                    + lines.rstrip()) if key_rule_off else without)
    assert b'<xccdf-1.2:platform idref="#machine"/>' in copy
    assert open(stored, "rb").read() == CONTENT
    assert sc.path_for_host(stored, os_key) == path


def test_a_new_content_file_gets_a_new_copy(stored):
    first = sc.path_for_host(stored, "rockylinux-8")
    with open(stored, "ab") as f:
        f.write(b"<!-- newer -->")
    second = sc.path_for_host(stored, "rockylinux-8")
    assert second != first and open(second, "rb").read().endswith(b"<!-- newer -->")


def test_content_of_another_system_is_left_alone(tmp_path):
    path = tmp_path / "ssg-ubuntu2404-ds.xml"
    path.write_bytes(CONTENT)
    assert sc.path_for_host(str(path), "rockylinux-8") == str(path)
    assert sc.path_for_host(str(tmp_path / "ssg-rhel8-ds.xml"), "rockylinux-8").endswith("ssg-rhel8-ds.xml")   # missing file


@pytest.mark.parametrize("os_key, same", [("rhel-8", True), ("rockylinux-8", False)])
def test_agent_and_agentless_scan_use_the_same_file(stored, monkeypatch, os_key, same):
    from types import SimpleNamespace
    from grc.routers import agents_router as ar
    used = []
    monkeypatch.setattr(oscap_runner, "_get_scan_verdicts", lambda host, creds, ds, profile: used.append(ds) or {"verdicts": {"r": "pass"}})
    oscap_runner.run_oscap({"oscap": {"rule_id": "r", "datastream": stored, "profile": "p"}}, {"ssh_host": "h", "host_os": os_key})
    monkeypatch.setattr(ar, "_SCAP_DIRS", (os.path.dirname(os.path.realpath(stored)),))
    monkeypatch.setattr(ar, "_agent_by_api_token", lambda db, authorization: SimpleNamespace(asset_id=7))
    db = SimpleNamespace(get=lambda model, id_: SimpleNamespace(os_normalized=os_key) if id_ == 7 else None)
    served = ar.download_datastream(p=stored, authorization="x", db=db).path
    assert open(served, "rb").read() == open(used[0], "rb").read()
    assert (open(served, "rb").read() == CONTENT) is same
