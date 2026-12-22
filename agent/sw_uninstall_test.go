package main

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"avaagent/collectors"
)

// swUninstFakes: an item recorded in one folder, a fake uninstall command, runner and "gone" check.
func swUninstFakes(t *testing.T, find func(swTarget) (swUninstall, string, string), code int, runErr error,
	gone bool, left int) (env *actionEnv, ran *int, stopped *[]int) {
	t.Helper()
	of, orun, ogone, owait, osettle := swUninstallFind, swUninstallRun, swUninstallGone, swUninstallWait, swUninstallSettle
	t.Cleanup(func() {
		swUninstallFind, swUninstallRun, swUninstallGone, swUninstallWait, swUninstallSettle = of, orun, ogone, owait, osettle
	})
	ran, stopped = new(int), new([]int)
	swUninstallFind = find
	swUninstallRun = func(u swUninstall, _ time.Duration) (int, string, error) { *ran++; return code, "boom output", runErr }
	swUninstallGone = func(swUninstall) bool { return gone }
	swUninstallWait, swUninstallSettle = time.Millisecond, 5*time.Millisecond
	dir := "/opt/Lab App"
	if isWin() {
		dir = `C:\Program Files\Lab App`
	}
	exe := dir + "/lab"
	if isWin() {
		exe = dir + `\lab.exe`
	}
	running := []collectors.AIProc{{PID: 4242, Path: exe}}
	env = &actionEnv{now: time.Now(), privileged: true,
		procs: func() ([]collectors.AIProc, error) {
			if len(*stopped) > 0 {
				return nil, nil
			}
			return running, nil
		},
		software: func() []sw { return []sw{{Name: "Lab App", Publisher: "Lab", InstallLocation: dir}} },
		dirFiles: func(string) []string { return make([]string, left) },
		stop:     func(p []int) { *stopped = append(*stopped, p...) },
		notify:   func(string) bool { return true }}
	return env, ran, stopped
}

func swUninstAction(t *testing.T, expect string) aiAction {
	dir := "/opt/Lab App"
	if isWin() {
		dir = `C:\Program Files\Lab App`
	}
	tj, _ := json.Marshal(swTarget{Type: "software", Name: "Lab App", Publisher: "Lab", Locations: []string{dir}, Expect: expect})
	return aiAction{ID: 9, Kind: "uninstall", Type: "software", Name: "Lab App", Target: string(tj)}
}

func swFindCmd(cmd string) func(swTarget) (swUninstall, string, string) {
	return func(swTarget) (swUninstall, string, string) { return swUninstall{Command: cmd}, "", "" }
}

func TestSoftwareUninstallRunsOnlyTheCheckedCommand(t *testing.T) {
	env, ran, stopped := swUninstFakes(t, swFindCmd("uninst /S"), 0, nil, true, 0)
	r := swUninstallDo(swUninstAction(t, "uninst /S --other"), env, actionResult{})
	if r.State != "changed" || *ran != 0 || len(*stopped) != 0 || r.Uninstall != "uninst /S" {
		t.Fatalf("a different command must never run: %+v ran %d", r, *ran)
	}
	if r := swUninstallDo(swUninstAction(t, ""), env, actionResult{}); r.State != "changed" || *ran != 0 {
		t.Fatalf("no checked command: nothing runs: %+v", r)
	}
	r = swUninstallDo(swUninstAction(t, "uninst /S"), env, actionResult{})
	if r.State != "done" || *ran != 1 || r.ExitCode == nil || *r.ExitCode != 0 || r.Stopped != 1 || !strings.HasPrefix(r.Detail, "Uninstalled") {
		t.Fatalf("%+v", r)
	}
}

func TestSoftwareUninstallSaysWhatIsLeft(t *testing.T) {
	env, _, _ := swUninstFakes(t, swFindCmd("u"), 0, nil, true, 2)
	if r := swUninstallDo(swUninstAction(t, "u"), env, actionResult{}); r.State != "partly" || !strings.Contains(r.Detail, "2 program file(s)") {
		t.Fatalf("%+v", r)
	}
	env, _, _ = swUninstFakes(t, swFindCmd("u"), 1603, nil, false, 0)
	if r := swUninstallDo(swUninstAction(t, "u"), env, actionResult{}); r.State != "failed" ||
		!strings.Contains(r.Detail, "exit code 1603") || !strings.Contains(r.Detail, "boom output") {
		t.Fatalf("%+v", r)
	}
	env, _, _ = swUninstFakes(t, swFindCmd("u"), -1, errUninstallTimeout, false, 0)
	if r := swUninstallDo(swUninstAction(t, "u"), env, actionResult{}); r.State != "failed" || !strings.Contains(r.Detail, "10 minutes") {
		t.Fatalf("%+v", r)
	}
	env, ran, _ := swUninstFakes(t, func(swTarget) (swUninstall, string, string) {
		return swUninstall{}, "not_supported", "per-user"
	}, 0, nil, true, 0)
	if r := swUninstallDo(swUninstAction(t, "u"), env, actionResult{}); r.State != "not_supported" || *ran != 0 {
		t.Fatalf("%+v", r)
	}
}

func TestSoftwareUninstallNeedsAdminAndIsSoftwareOnly(t *testing.T) {
	pub, priv := actionKeys(t)
	env, ran, _ := swUninstFakes(t, swFindCmd("u"), 0, nil, true, 0)
	env.pub, env.tokenHash, env.privileged = pub, "h", false
	a := swUninstAction(t, "u")
	a.ExpiresAt = time.Now().Add(time.Hour).UTC().Format(time.RFC3339)
	if r := actionDo(signed(priv, a, "h"), env); r.State != "needs_admin" || *ran != 0 {
		t.Fatalf("%+v", r)
	}
	a.Type, a.Key = "ai", "cursor"
	env.privileged = true
	if r := actionDo(signed(priv, a, "h"), env); r.State != "not_supported" || *ran != 0 {
		t.Fatalf("an AI tool is uninstalled through its software entry: %+v", r)
	}
}

func isWin() bool { return goosName() == "windows" }

func jsonText(v any) (string, error) { b, err := json.Marshal(v); return string(b), err }
