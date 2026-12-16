//go:build windows

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/windows"

	"avaagent/collectors"
)

// TestBlockLiveWindows proves block and unblock on THIS PC with a harmless program built here, in a temp folder:
// it is started, matched like a catalogue tool, stopped, firewalled, then unblocked. It never touches another
// program. Run it only on purpose:
//
//	set CAIVA_BLOCK_LIVE=1 && go test -run TestBlockLiveWindows -v -count=1 .
//
// Elevated (Run as administrator) it proves the firewall rule too; not elevated, adding the rule must fail with a
// clear "failed" result while the process is still stopped.
func TestBlockLiveWindows(t *testing.T) {
	if os.Getenv("CAIVA_BLOCK_LIVE") != "1" {
		t.Skip("set CAIVA_BLOCK_LIVE=1 to run the live block test on this PC")
	}
	const key = "caiva-block-test"
	rule := blockRuleName(key)
	t.Cleanup(func() { _, _ = netsh("delete", "rule", "name="+rule) })

	dir := filepath.Join(t.TempDir(), "caiva test tool") // a space: the program= argument must survive quoting
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	src := filepath.Join(dir, "main.go")
	_ = os.WriteFile(src, []byte("package main\n\nimport \"time\"\n\nfunc main() { time.Sleep(10 * time.Minute) }\n"), 0o644)
	exe := filepath.Join(dir, key+".exe")
	build := exec.Command(filepath.Join(runtime.GOROOT(), "bin", "go"), "build", "-o", exe, src)
	build.Dir = dir
	build.Env = append(os.Environ(), "GOTOOLCHAIN=local", "GO111MODULE=off")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build test program: %v\n%s", err, out)
	}
	proc := exec.Command(exe)
	if err := proc.Start(); err != nil {
		t.Fatal(err)
	}
	exited := make(chan error, 1)
	go func() { exited <- proc.Wait() }()
	t.Cleanup(func() { _ = proc.Process.Kill() })
	time.Sleep(time.Second)

	cat := &collectors.AICatalogue{Entries: []collectors.AIEntry{{Key: key, Name: "CAIVA block test", Category: "desktop_app",
		Procs: []string{key}, Paths: map[string][]string{"win": {exe}}}}}
	wb := winBlocker{idx: newAIIndex(cat, "windows", nil),
		procs: blockProcs}
	elevated := windows.GetCurrentProcessToken().IsElevated()

	st, res := blockReconcile("windows", []blockWant{{Key: key}}, nil, wb)
	t.Logf("block: %+v (elevated=%v)", res, elevated)
	select {
	case <-exited:
		t.Log("the test program was stopped")
	case <-time.After(15 * time.Second):
		t.Fatal("the test program is still running")
	}
	if len(res) != 1 {
		t.Fatalf("results %+v", res)
	}
	if elevated {
		if res[0].State != "blocked" || !wb.ruleExists(rule) {
			t.Fatalf("not blocked: %+v", res)
		}
		out, _ := netsh("show", "rule", "name="+rule, "verbose")
		t.Logf("rule:\n%s", out)
		if !strings.Contains(strings.ToLower(out), strings.ToLower(exe)) || !strings.Contains(out, "Block") {
			t.Fatalf("the rule does not block the test program:\n%s", out)
		}
	} else if res[0].State != "failed" || !strings.Contains(res[0].Detail, "of 1 programs") {
		t.Fatalf("not elevated, the rule must fail with its reason: %+v", res)
	}

	st, res = blockReconcile("windows", nil, st, wb)
	t.Logf("unblock: %+v", res)
	if len(res) != 1 || res[0].State != "unblocked" || len(st) != 0 || wb.ruleExists(rule) {
		t.Fatalf("not unblocked: %+v (rule left: %v)", res, wb.ruleExists(rule))
	}
	if _, err := os.Stat(exe); err != nil {
		t.Fatalf("the program file must never be deleted: %v", err)
	}
}
