"""A scan whose lane tools could not even start must not read as a clean 'done, 0 findings'."""
from grc.modules.pentest import service as svc


def _run(results):
    svc._scan_watch_start()
    try:
        for r in results:
            svc._scan_watch_note(r)
        return svc._scan_gap_verdict(0), svc._scan_gap_verdict(3)
    finally:
        svc._scan_watch_stop()


def test_no_docker_and_nothing_ran_fails_honestly():
    (st0, note0), (st3, note3) = _run([
        {"error": "bash: line 1: docker: command not found", "stderr": "", "rc": 127},
        {"error": "lane image ava-repo-scan not built", "stderr": ""},
    ])
    assert st0 == "failed" and "NOT a clean result" in note0 and "docker: command not found" in note0
    assert st3 is None and "partial" in note3      # findings came from elsewhere -> done, flagged partial


def test_tools_that_ran_keep_a_zero_result_clean():
    (st, note), _ = _run([{"error": None, "stdout": "", "stderr": ""}])
    assert (st, note) == (None, None)


def test_a_tool_that_ran_but_timed_out_is_not_counted_as_missing():
    (st, note), _ = _run([{"error": "stopped at 400s cap — no confirmation yet", "stderr": ""}])
    assert (st, note) == (None, None)


def test_missing_runtime_with_another_tool_ran_is_partial_not_failed():
    (st, note), _ = _run([{"error": None, "stdout": "x"}, {"error": "[WinError 2] The system cannot find the file specified"}])
    assert st is None and "partial" in note


def test_a_tool_that_started_and_printed_its_own_errors_ran():
    (st, note), _ = _run([{"error": "sh: grype: command not found", "stderr": "sh: grype: command not found", "rc": 127},
                          {"error": "cat: /etc/foo: No such file or directory", "rc": 1}])
    assert (st, note) == (None, None)


def test_nothing_recorded_outside_a_scan_job():
    svc._scan_watch_stop()
    svc._scan_watch_note({"error": "docker: command not found"})
    assert svc._scan_gap_verdict(0) == (None, None)


def test_tool_self_reported_partial_coverage_lands_on_the_job_note():
    (st, note), _ = _run([{"error": None, "stdout": "{}", "stderr":
                           "noise\nAVA-PARTIAL: semgrep scanned 900 of 2500 in-scope files within its 900s budget"}])
    assert st is None and "Partial coverage" in note and "semgrep scanned 900 of 2500" in note


def test_tool_cut_off_by_a_cap_is_reported_partial_not_missing():
    svc._scan_watch_start()
    try:
        svc._scan_watch_note({"error": None, "stdout": "x"})
        svc._scan_watch_partial("detect-secrets timed out at its 900s cap")
        st, note = svc._scan_gap_verdict(5)
        assert st is None and "detect-secrets timed out at its 900s cap" in note
    finally:
        svc._scan_watch_stop()


def test_partial_outside_a_scan_job_is_ignored():
    svc._scan_watch_stop()
    svc._scan_watch_partial("semgrep scanned 1 of 2")
    svc._scan_watch_note({"error": None, "stderr": "AVA-PARTIAL: semgrep scanned 1 of 2"})
    assert svc._scan_gap_verdict(0) == (None, None)


def test_wrapper_keeps_the_tool_result_and_records(monkeypatch):
    monkeypatch.setattr(svc, "_lane_container_run_raw", lambda *a, **k: {"stdout": "", "stderr": "", "rc": 127,
                                                                          "error": "docker: command not found"})
    svc._scan_watch_start()
    try:
        res = svc._lane_container_run("repo", ["grype", "x"], timeout=5, phase="scan")
        assert res["error"] == "docker: command not found"
        assert svc._scan_gap_verdict(0)[0] == "failed"
    finally:
        svc._scan_watch_stop()

def test_saved_github_credential_reaches_the_clone(monkeypatch):
    # _repo_token_for hands a saved GitHub PAT over as "gh_token"; the clone must use it (private repos).
    seen = {}

    def fake_run(argv, env=None, **kw):
        seen["token"] = env.get("AVA_GIT_TOKEN")
        seen["askpass"] = env.get("GIT_ASKPASS")
        class R:
            returncode, stderr = 1, "fatal: nope"
        return R()

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(svc.subprocess, "run", fake_run)
    assert svc._clone_repo_target("https://github.com/o/private", {"type": "token", "gh_token": "ghp_test"}) is None
    assert seen == {"token": "ghp_test", "askpass": seen["askpass"]} and seen["askpass"]

def test_repo_secret_downgraded_to_info_is_never_armed():
    # test/fixture path or placeholder value -> scanner sets info; the exploit decision must not arm it
    base = {"source": "ai-pentest:gitleaks", "vuln_id": "AIPT-REPO-1-gitleaks-abc123",
            "title": "Hardcoded secret (aws) in web/page.tsx:9", "affected_component": "web/page.tsx"}
    noise = dict(base, severity="info")
    assert svc._decide_exploitability(noise, svc._exploit_tool_for(noise), "internal")[1] == "not-exploitable"
    real = dict(base, severity="high")
    assert svc._exploit_tool_for(real)[0] == "trufflehog"        # a real-severity secret keeps its prover
