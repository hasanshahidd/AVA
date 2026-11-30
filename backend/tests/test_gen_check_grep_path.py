"""PDF-ingest check synthesis: a grep is only generated against a real absolute file path. Audit prose after the
pattern ("Evaluation:", "(Note") produced broken commands such as `grep -E 'load_module' Evaluation:` (CIS NGINX)."""
from grc.modules.compliance_plugins.pdf_ingest.gen_check import synthesise


def test_grep_against_an_absolute_path_is_synthesised():
    d, auto = synthesise("Run: grep -i 'PermitRootLogin' /etc/ssh/sshd_config", "linux_ssh", rule_id="5.2.10")
    assert d.get("command") == "grep -E 'PermitRootLogin' /etc/ssh/sshd_config" and auto


def test_grep_followed_by_prose_is_not_turned_into_a_command():
    for audit in ("1. Audit Dynamic Modules (Actionable):Run nginx -T | grep -E 'load_module' Evaluation: review the list",
                  "1. Identify the User:nginx -T 2>/dev/null | grep -i \"^user\"\n(Note the user name)"):
        d, _ = synthesise(audit, "linux_ssh", rule_id="2.1.1")
        assert "Evaluation:" not in str(d.get("command")) and "(Note" not in str(d.get("command"))
