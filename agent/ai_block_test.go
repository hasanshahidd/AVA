package main

import (
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"testing"

	"avaagent/collectors"
)

type fakeBlocker struct {
	exes   map[string][]string
	pids   map[string][]int
	err    error
	rules  map[string][]string
	killed []int
	addErr error
	delErr error
}

func newFake() *fakeBlocker { return &fakeBlocker{rules: map[string][]string{}} }

func (f *fakeBlocker) find([]string) (map[string][]string, map[string][]int, error) {
	return f.exes, f.pids, f.err
}
func (f *fakeBlocker) kill(pid int) error          { f.killed = append(f.killed, pid); return nil }
func (f *fakeBlocker) ruleExists(name string) bool { return len(f.rules[name]) > 0 }
func (f *fakeBlocker) addRule(name, exe string) error {
	if f.addErr != nil {
		return f.addErr
	}
	f.rules[name] = append(f.rules[name], exe)
	return nil
}
func (f *fakeBlocker) delRule(name string) error {
	if f.delErr != nil {
		return f.delErr
	}
	delete(f.rules, name)
	return nil
}

var cursor = []blockWant{{Key: "cursor", Name: "Cursor"}}

func TestBlockRuleName(t *testing.T) {
	for in, want := range map[string]string{"cursor": "CAIVA-AI-Block-cursor", "GitHub Copilot": "CAIVA-AI-Block-github-copilot",
		`a"b&c`: "CAIVA-AI-Block-a-b-c", "py-openai": "CAIVA-AI-Block-py-openai"} {
		if got := blockRuleName(in); got != want {
			t.Errorf("blockRuleName(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestBlockThenUnblockOnWindows(t *testing.T) {
	f := newFake()
	f.exes = map[string][]string{"cursor": {`C:\Users\a\Cursor\Cursor.exe`, `C:\Users\a\Cursor\Cursor.exe`, `C:\Users\b\Cursor\Cursor.exe`}}
	f.pids = map[string][]int{"cursor": {101, 102}}
	st, res := blockReconcile("windows", cursor, map[string]blockApplied{}, f)
	if len(res) != 1 || res[0].State != "blocked" || !reflect.DeepEqual(res[0].Programs, []string{"Cursor.exe", "Cursor.exe"}) {
		t.Fatalf("block results = %+v", res)
	}
	if !reflect.DeepEqual(f.killed, []int{101, 102}) || len(f.rules["CAIVA-AI-Block-cursor"]) != 2 {
		t.Fatalf("killed %v rules %v", f.killed, f.rules)
	}
	// the same list again: processes stopped again, nothing re-added, nothing reported
	f.killed = nil
	st2, res := blockReconcile("windows", cursor, st, f)
	if len(res) != 0 || len(f.killed) != 2 || len(f.rules["CAIVA-AI-Block-cursor"]) != 2 {
		t.Fatalf("repeat: res %+v killed %v rules %v", res, f.killed, f.rules)
	}
	// a new program appears: the rules are rewritten, not doubled
	f.exes["cursor"] = append(f.exes["cursor"], `D:\Apps\Cursor\Cursor.exe`)
	st3, res := blockReconcile("windows", cursor, st2, f)
	if len(res) != 1 || len(f.rules["CAIVA-AI-Block-cursor"]) != 3 {
		t.Fatalf("new program: res %+v rules %v", res, f.rules)
	}
	// dropped from the list (approved again / switch off): rules removed, reported once
	st4, res := blockReconcile("windows", nil, st3, f)
	if len(res) != 1 || res[0].State != "unblocked" || len(f.rules) != 0 || len(st4) != 0 {
		t.Fatalf("unblock: res %+v rules %v state %v", res, f.rules, st4)
	}
}

func TestBlockFailuresAreReported(t *testing.T) {
	f := newFake()
	f.exes = map[string][]string{"cursor": {`C:\x\Cursor.exe`}}
	f.addErr = errors.New("The requested operation requires elevation (Run as administrator).")
	st, res := blockReconcile("windows", cursor, nil, f)
	if len(res) != 1 || res[0].State != "failed" || st["cursor"].State != "failed" {
		t.Fatalf("add failure: %+v", res)
	}
	// still failing the same way: not reported again; fixed: blocked
	if _, res = blockReconcile("windows", cursor, st, f); len(res) != 0 {
		t.Fatalf("same failure re-reported: %+v", res)
	}
	f.addErr = nil
	if _, res = blockReconcile("windows", cursor, st, f); len(res) != 1 || res[0].State != "blocked" {
		t.Fatalf("recovered: %+v", res)
	}
	// a failed unblock keeps the key so it is retried
	f.delErr = errors.New("access denied")
	f.rules["CAIVA-AI-Block-cursor"] = []string{"x"}
	st, res = blockReconcile("windows", nil, map[string]blockApplied{"cursor": {State: "blocked"}}, f)
	if len(res) != 1 || res[0].State != "failed" || st["cursor"].State != "failed" {
		t.Fatalf("unblock failure: %+v %+v", res, st)
	}
	// the process list failing
	g := newFake()
	g.err = errors.New("process list: empty")
	if _, res = blockReconcile("windows", cursor, nil, g); len(res) != 1 || res[0].State != "failed" {
		t.Fatalf("find failure: %+v", res)
	}
}

func TestBlockNotFoundAndNotSupported(t *testing.T) {
	f := newFake()
	st, res := blockReconcile("windows", cursor, nil, f)
	if len(res) != 1 || res[0].State != "not_found" || len(f.rules) != 0 {
		t.Fatalf("not found: %+v", res)
	}
	if _, res = blockReconcile("windows", nil, st, f); len(res) != 0 {
		t.Fatalf("never blocked, nothing to undo or report: %+v", res)
	}
	for _, goos := range []string{"linux", "darwin"} {
		st, res := blockReconcile(goos, cursor, nil, f)
		if len(res) != 1 || res[0].State != "not_supported" {
			t.Fatalf("%s: %+v", goos, res)
		}
		if _, res = blockReconcile(goos, cursor, st, f); len(res) != 0 {
			t.Fatalf("%s reported twice: %+v", goos, res)
		}
	}
}

func TestBlockInstallExesMatchesOnlyTheToolsNames(t *testing.T) {
	dir := t.TempDir()
	for _, p := range []string{"app-1.2/Cursor.exe", "app-1.2/Updater.exe", "server.exe", "a/b/c/d/Cursor.exe"} {
		full := filepath.Join(dir, filepath.FromSlash(p))
		_ = os.MkdirAll(filepath.Dir(full), 0o755)
		_ = os.WriteFile(full, []byte("x"), 0o644)
	}
	e := &collectors.AIEntry{Key: "cursor", Procs: []string{"cursor", "server"}}
	got := blockInstallExes(filepath.Join(dir, "Cursor.exe"), e)
	want := []string{filepath.Join(dir, `app-1.2`, "Cursor.exe")} // "server" is generic; d\ is too deep
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v want %v", got, want)
	}
}

func TestBlockSafeNeverWindowsOrSelf(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("Windows paths; Linux and macOS: TestBlockSafeUnixNeverSystemOrSelf")
	}
	self, _ := os.Executable()
	if blockSafe(self) || blockSafe(`C:\Windows\System32\svchost.exe`) || blockSafe(`C:\x\notes.txt`) {
		t.Fatal("unsafe program accepted")
	}
	if !blockSafe(`C:\Users\a\AppData\Local\Programs\cursor\Cursor.exe`) {
		t.Fatal("a tool's program refused")
	}
}
