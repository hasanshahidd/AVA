"""CIS 'Disabled or Not Installed': a missing service is compliant (live: PNRPAutoReg on HP-PC was failed)."""
from grc.modules.compliance_plugins.runners.winrm_runner import evaluate_windows_result

CD = {"command": "Get-Service -Name 'PNRPAutoReg' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty StartType",
      "expect": {"kind": "stdout_regex", "value": r"^\s*Disabled\s*$"}}


def test_missing_service_passes():
    assert evaluate_windows_result(CD, "", 1).status == "passed"


def test_running_service_still_fails_and_disabled_still_passes():
    assert evaluate_windows_result(CD, "Manual\r\n", 0).status == "failed"
    assert evaluate_windows_result(CD, "Disabled\r\n", 0).status == "passed"


def test_empty_registry_style_read_is_unchanged():
    cd = {"command": "secedit /export /cfg x.inf", "expect": {"kind": "stdout_regex", "value": r"^\s*Disabled\s*$"}}
    assert evaluate_windows_result(cd, "", 1).status == "failed"
