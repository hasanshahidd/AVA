"""Agentless SSH must never contradict the root agent (live nginx@tor1: 7 rules failed agentless, passed on the agent)."""
from grc.modules.compliance_plugins.runners.ssh_runner import evaluate_ssh_result

NGINX = {"command": "nginx -T 2>/dev/null | grep -E '^user'", "expect": {"kind": "exit_zero"}}


DENIED = 'nginx: [emerg] open() "/run/nginx.pid" failed (13: Permission denied)'


def test_non_root_login_refused_is_indeterminate_not_fail():
    r = evaluate_ssh_result(NGINX, "", 1, DENIED, login_is_root=False)
    assert r.status == "error" and "NOT a fail" in r.summary


def test_non_root_login_with_no_refusal_keeps_the_real_fail():
    assert evaluate_ssh_result(NGINX, "", 1, "", login_is_root=False).status == "failed"


def test_root_login_and_agent_keep_the_real_verdict():
    assert evaluate_ssh_result(NGINX, "", 1, DENIED, login_is_root=True).status == "failed"
    assert evaluate_ssh_result(NGINX, "", 1).status == "failed"            # agent path: default root
    assert evaluate_ssh_result(NGINX, "user www-data;\n", 0, login_is_root=False).status == "passed"


def test_non_root_without_swallowed_errors_still_fails():
    cd = {"command": "grep -E '^PermitRootLogin no' /etc/ssh/sshd_config", "expect": {"kind": "exit_zero"}}
    assert evaluate_ssh_result(cd, "", 1, login_is_root=False).status == "failed"


def test_command_not_found_matches_the_agent():
    r = evaluate_ssh_result({"command": "dnf info nginx", "expect": {"kind": "exit_zero"}}, "", 127,
                            "bash: dnf: command not found")
    assert r.status == "error" and r.summary.startswith("Could not evaluate")
