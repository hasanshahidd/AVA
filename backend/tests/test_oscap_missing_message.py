"""A target without OpenSCAP must give an actionable message, not a raw shell error."""
from grc.modules.compliance_plugins.runners.oscap_runner import _oscap_missing


def test_missing_oscap_on_target_is_detected():
    assert _oscap_missing(127, "")
    assert _oscap_missing(1, "bash: oscap: command not found")
    assert _oscap_missing(1, "sh: 1: oscap: not found")
    assert _oscap_missing(1, "sudo: oscap: command not found")


def test_real_openscap_errors_are_not_masked():
    assert not _oscap_missing(1, "OpenSCAP Error: Unable to open file: '/tmp/ds.xml'")
    assert not _oscap_missing(1, "Failed to connect!")
    assert not _oscap_missing(255, "ssh: connect to host 10.0.0.9 port 22: Connection refused")
