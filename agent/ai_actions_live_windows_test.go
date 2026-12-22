//go:build windows

package main

import (
	"crypto/ed25519"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
	"time"

	"avaagent/collectors"
)

// TestActionLiveWindows proves "stop now" and "keep stopped" (deny run) on THIS PC with a harmless program built here
// in a temp folder; nothing else is matched or touched. Run it only on purpose:
//
//	set CAIVA_ACTION_LIVE=1 && go test -run TestActionLiveWindows -v -count=1 .
//
// Stopping one's own process and changing one's own file's permissions need no administrator rights.
func TestActionLiveWindows(t *testing.T) {
	if os.Getenv("CAIVA_ACTION_LIVE") != "1" {
		t.Skip("set CAIVA_ACTION_LIVE=1 to run the live action test on this PC")
	}
	const key = "caiva-action-test"
	dir := filepath.Join(t.TempDir(), "caiva action tool")
	_ = os.MkdirAll(dir, 0o755)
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

	cat := &collectors.AICatalogue{Entries: []collectors.AIEntry{{Key: key, Name: "CAIVA action test", Category: "desktop_app",
		Procs: []string{key}, Paths: map[string][]string{"win": {exe}}}}}
	idx := newAIIndex(cat, "windows", nil)
	pub, priv, _ := ed25519.GenerateKey(nil)
	var told []string
	env := &actionEnv{now: time.Now(), tokenHash: "h", pub: pub, privileged: true, idx: idx, procs: blockProcs,
		stop: actionStop, notify: func(n string) bool { told = append(told, n); return true }}
	a := aiAction{ID: 1, Kind: "preview", Type: "ai", Key: key, Name: "CAIVA action test", AssetID: 1,
		ExpiresAt: time.Now().Add(time.Hour).UTC().Format(time.RFC3339)}
	if r := actionDo(signed(priv, a, "h"), env); r.State != "done" || len(r.Programs) != 1 {
		t.Fatalf("preview: %+v", r)
	}
	select {
	case <-exited:
		t.Fatal("a preview must not stop anything")
	default:
	}
	a.ID, a.Kind = 2, "stop"
	r := actionDo(signed(priv, a, "h"), env)
	t.Logf("stop: %+v", r)
	select {
	case <-exited:
	case <-time.After(15 * time.Second):
		t.Fatal("the test program is still running")
	}
	if r.State != "done" || r.Stopped != 1 || len(told) != 1 {
		t.Fatalf("stop result %+v told %v", r, told)
	}

	// any software (not only AI): stop by this PC's recorded install folder, never by name
	sw2 := exec.Command(exe)
	if err := sw2.Start(); err != nil {
		t.Fatal(err)
	}
	swExited := make(chan error, 1)
	go func() { swExited <- sw2.Wait() }()
	t.Cleanup(func() { _ = sw2.Process.Kill() })
	time.Sleep(time.Second)
	env.software = func() []sw { return []sw{{Name: "CAIVA action test", Publisher: "CAIVA", InstallLocation: dir}} }
	env.dirFiles = swDirFiles
	sa := aiAction{ID: 3, Kind: "preview", Type: "software", Key: "caiva action test|caiva", Name: "CAIVA action test", AssetID: 1,
		Target: swTargetJSONFor("CAIVA action test", "CAIVA", dir), ExpiresAt: a.ExpiresAt}
	if r := actionDo(signed(priv, sa, "h"), env); r.State != "done" || len(r.Files) != 1 || len(r.Processes) != 1 {
		t.Fatalf("software preview: %+v", r)
	}
	sa.ID, sa.Kind = 4, "stop"
	if r := actionDo(signed(priv, sa, "h"), env); r.State != "done" || r.Stopped != 1 {
		t.Fatalf("software stop: %+v", r)
	}
	select {
	case <-swExited:
	case <-time.After(15 * time.Second):
		t.Fatal("the software test program is still running")
	}

	// keep stopped: deny run on the exact file, then allow it again
	wb := winBlocker{idx: idx, procs: blockProcs}
	if !wb.own(key, exe) {
		t.Fatal("the test program is in its own folder")
	}
	if err := wb.denyRun(exe); err != nil {
		t.Fatalf("deny run: %v", err)
	}
	t.Cleanup(func() { _ = wb.allowRun(exe) })
	if err := exec.Command(exe).Start(); err == nil {
		t.Fatal("the program still starts after deny run")
	} else {
		t.Logf("start refused as expected: %v", err)
	}
	if err := wb.allowRun(exe); err != nil {
		t.Fatalf("allow run: %v", err)
	}
	again := exec.Command(exe)
	if err := again.Start(); err != nil {
		t.Fatalf("the program must start again after allow: %v", err)
	}
	_ = again.Process.Kill()
	if _, err := os.Stat(exe); err != nil {
		t.Fatalf("the program file must never be deleted: %v", err)
	}
}
