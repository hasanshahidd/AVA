//go:build linux

package main

// Live Linux check of the real blocker (processes from /proc, TERM then KILL, chmod and exact restore).
// Runs only with CAIVA_BLOCK_LIVE=1, as root, ideally in its own PID namespace:
//   sudo CAIVA_BLOCK_LIVE=1 unshare --pid --fork --mount-proc ./avaagent.test -test.run TestBlockLiveLinux -test.v
// It uses a made-up tool name and a temporary folder; nothing else on the computer can match.

import (
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"avaagent/collectors"
)

const liveTool = "caiva-dummy-ai"

// TestBlockLiveHelper is the dummy "AI tool": it ignores TERM (so KILL is needed) and sleeps.
func TestBlockLiveHelper(t *testing.T) {
	if os.Getenv("CAIVA_BLOCK_HELPER") != "1" {
		t.Skip("helper process only")
	}
	signal.Ignore(syscall.SIGTERM)
	time.Sleep(time.Minute)
}

func TestBlockLiveLinux(t *testing.T) {
	if os.Getenv("CAIVA_BLOCK_LIVE") != "1" || os.Geteuid() != 0 {
		t.Skip("set CAIVA_BLOCK_LIVE=1 and run as root")
	}
	dir := t.TempDir()
	bin := filepath.Join(dir, liveTool)
	self, _ := os.Executable()
	b, err := os.ReadFile(self)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(bin, b, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(bin, fs4755); err != nil { // setuid: the exact mode must come back
		t.Fatal(err)
	}
	cmd := exec.Command(bin, "-test.run", "^TestBlockLiveHelper$")
	cmd.Env = append(os.Environ(), "CAIVA_BLOCK_HELPER=1")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	done := make(chan struct{})
	go func() { _ = cmd.Wait(); close(done) }()
	time.Sleep(500 * time.Millisecond)

	on := true
	cat := &collectors.AICatalogue{Enabled: &on, Entries: []collectors.AIEntry{
		{Key: liveTool, Name: "CAIVA dummy AI", Procs: []string{liveTool}, Paths: map[string][]string{"linux": {bin}}}}}
	pb := posixBlocker{idx: newAIIndex(cat, "linux", nil)}
	want := []blockWant{{Key: liveTool, Name: "CAIVA dummy AI"}}

	start := time.Now()
	st, res := blockReconcileUnix(want, nil, true, pb, noSave)
	t.Logf("block: %+v in %s", res, time.Since(start).Round(time.Millisecond))
	if len(res) != 1 || res[0].State != "blocked" {
		t.Fatalf("block: %+v", res)
	}
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("the dummy tool is still running (it ignores TERM, so KILL should have stopped it)")
	}
	if fi, _ := os.Stat(bin); fi.Mode()&0o111 != 0 {
		t.Fatalf("still runnable: %v", fi.Mode())
	}
	if err := exec.Command(bin, "-test.run", "^$").Run(); err == nil {
		t.Fatal("the blocked program could still start")
	}

	// an update gives the permission back: the 5-minute re-check removes it again
	_ = os.Chmod(bin, 0o755)
	st, res = blockReconcileUnix(want, st, true, pb, noSave)
	if fi, _ := os.Stat(bin); len(res) != 0 || fi.Mode()&0o111 != 0 {
		t.Fatalf("re-check: %+v %v", res, fi.Mode())
	}

	st, res = blockReconcileUnix(nil, st, true, pb, noSave)
	fi, _ := os.Stat(bin)
	t.Logf("unblock: %+v mode now %v", res, fi.Mode())
	if len(res) != 1 || res[0].State != "unblocked" || len(st) != 0 || fi.Mode()&(blockModeBits) != fs4755 {
		t.Fatalf("unblock: %+v %v", res, fi.Mode())
	}
	if err := exec.Command(bin, "-test.run", "^$").Run(); err != nil {
		t.Fatalf("the program cannot start after unblock: %v", err)
	}
}

const fs4755 = os.ModeSetuid | 0o755

func noSave(map[string]blockApplied) error { return nil }

// Live: LM Studio's Linux program is "lms" at ~/.lmstudio/bin/lms (catalogue path), too short to match by name.
// Not running, it is still blocked by its exact catalogue file and its permission comes back exactly on unblock.
func TestBlockLiveLinuxShortNamedCatalogueFile(t *testing.T) {
	if os.Getenv("CAIVA_BLOCK_LIVE") != "1" || os.Geteuid() != 0 {
		t.Skip("set CAIVA_BLOCK_LIVE=1 and run as root")
	}
	home := t.TempDir()
	bin := filepath.Join(home, ".lmstudio", "bin", "lms")
	if err := os.MkdirAll(filepath.Dir(bin), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(bin, []byte("#!/bin/sh\nexit 0\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	on := true
	cat := &collectors.AICatalogue{Enabled: &on, Entries: []collectors.AIEntry{{Key: "lmstudio", Name: "LM Studio",
		Procs: []string{"lm studio", "lms"}, Paths: map[string][]string{"linux": {"~/.lmstudio/bin/lms"}}}}}
	pb := posixBlocker{idx: newAIIndex(cat, "linux", []aiHome{{User: "tester", Dir: home}})}
	want := []blockWant{{Key: "lmstudio", Name: "LM Studio"}}

	st, res := blockReconcileUnix(want, nil, true, pb, noSave)
	t.Logf("block: %+v", res)
	if len(res) != 1 || res[0].State != "blocked" {
		t.Fatalf("block: %+v", res)
	}
	if err := exec.Command(bin).Run(); err == nil {
		t.Fatal("the blocked lms could still start")
	}
	st, res = blockReconcileUnix(nil, st, true, pb, noSave)
	fi, _ := os.Stat(bin)
	t.Logf("unblock: %+v mode now %v", res, fi.Mode())
	if len(res) != 1 || res[0].State != "unblocked" || len(st) != 0 || fi.Mode().Perm() != 0o755 {
		t.Fatalf("unblock: %+v %v", res, fi.Mode())
	}
	if err := exec.Command(bin).Run(); err != nil {
		t.Fatalf("lms cannot start after unblock: %v", err)
	}
}
