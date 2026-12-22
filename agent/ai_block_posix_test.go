package main

import (
	"errors"
	"io/fs"
	"os"
	"reflect"
	"testing"

	"avaagent/collectors"
)

// fakeUnix: files are a map of path -> mode; nothing on the computer is touched.
type fakeUnix struct {
	exes     map[string][]string
	pids     map[string][]int
	unsure   map[string]int
	err      error
	files    map[string]fs.FileMode
	stopped  []int
	chmodErr error
	saved    []map[string]blockApplied // what save() wrote, in order
	saveErr  error
	log      []string // chmod / stop, in order
}

func newFakeUnix() *fakeUnix { return &fakeUnix{files: map[string]fs.FileMode{}} }

func (f *fakeUnix) find([]string) (unixFound, error) {
	return unixFound{exes: f.exes, pids: f.pids, unsure: f.unsure}, f.err
}
func (f *fakeUnix) stop(p []int) {
	if len(p) > 0 {
		f.log = append(f.log, "stop")
	}
	f.stopped = append(f.stopped, p...)
}
func (f *fakeUnix) save(m map[string]blockApplied) error {
	if f.saveErr != nil {
		return f.saveErr
	}
	cp := map[string]blockApplied{}
	for k, v := range m {
		cp[k] = v
	}
	f.saved = append(f.saved, cp)
	return nil
}
func (f *fakeUnix) mode(p string) (fs.FileMode, error) {
	m, ok := f.files[p]
	if !ok {
		return 0, fs.ErrNotExist
	}
	return m, nil
}
func (f *fakeUnix) chmod(p string, m fs.FileMode) error {
	if _, ok := f.files[p]; !ok {
		return fs.ErrNotExist
	}
	if f.chmodErr != nil {
		return f.chmodErr
	}
	f.files[p] = m
	f.log = append(f.log, "chmod")
	return nil
}

const cursorBin = "/opt/cursor/cursor"

func TestUnixBlockStopsAndRemovesRunPermissionThenPutsItBackExactly(t *testing.T) {
	f := newFakeUnix()
	f.files[cursorBin] = fs.ModeSetuid | 0o755 // setuid kept on unblock
	f.exes = map[string][]string{"cursor": {cursorBin, cursorBin}}
	f.pids = map[string][]int{"cursor": {42, 43}}

	st, res := blockReconcileUnix(cursor, nil, true, f, f.save)
	if len(res) != 1 || res[0].State != "blocked" || !reflect.DeepEqual(res[0].Programs, []string{"cursor"}) {
		t.Fatalf("block: %+v", res)
	}
	if f.files[cursorBin] != fs.ModeSetuid|0o644 || !reflect.DeepEqual(f.stopped, []int{42, 43}) {
		t.Fatalf("mode %o stopped %v", f.files[cursorBin], f.stopped)
	}
	if st["cursor"].Modes[cursorBin] != uint32(fs.ModeSetuid|0o755) {
		t.Fatalf("saved %+v", st["cursor"])
	}

	// re-check: nothing new to report; an update that gave the permission back is undone, the ORIGINAL mode is kept
	f.files[cursorBin] = 0o755
	st, res = blockReconcileUnix(cursor, st, true, f, f.save)
	if len(res) != 0 || f.files[cursorBin] != 0o644 || st["cursor"].Modes[cursorBin] != uint32(fs.ModeSetuid|0o755) {
		t.Fatalf("re-check: %+v mode %o %+v", res, f.files[cursorBin], st["cursor"])
	}

	// a newly installed copy is covered and reported
	f.files["/home/a/cursor/cursor"] = 0o700
	f.exes["cursor"] = append(f.exes["cursor"], "/home/a/cursor/cursor")
	st, res = blockReconcileUnix(cursor, st, true, f, f.save)
	if len(res) != 1 || len(res[0].Programs) != 2 || f.files["/home/a/cursor/cursor"] != 0o600 {
		t.Fatalf("new copy: %+v", res)
	}

	// approved again: every file gets its exact mode back, nothing is left in the state
	st, res = blockReconcileUnix(nil, st, true, f, f.save)
	if len(res) != 1 || res[0].State != "unblocked" || len(st) != 0 {
		t.Fatalf("unblock: %+v %+v", res, st)
	}
	if f.files[cursorBin] != fs.ModeSetuid|0o755 || f.files["/home/a/cursor/cursor"] != 0o700 {
		t.Fatalf("restored %o %o", f.files[cursorBin], f.files["/home/a/cursor/cursor"])
	}
}

func TestUnixSwitchOffUnblocksAndOnlyReports(t *testing.T) {
	f := newFakeUnix()
	f.files[cursorBin] = 0o755
	f.exes = map[string][]string{"cursor": {cursorBin}}
	st, _ := blockReconcileUnix(cursor, nil, true, f, f.save)

	st, res := blockReconcileUnix(cursor, st, false, f, f.save)
	if len(res) != 2 || res[0].State != "unblocked" || res[1].State != "not_supported" || f.files[cursorBin] != 0o755 {
		t.Fatalf("switch off: %+v mode %o", res, f.files[cursorBin])
	}
	f.stopped = nil
	if _, res = blockReconcileUnix(cursor, st, false, f, f.save); len(res) != 0 || len(f.stopped) != 0 {
		t.Fatalf("switch still off: %+v stopped %v", res, f.stopped)
	}
}

func TestUnixUninstalledFileNeedsNothingOnUnblock(t *testing.T) {
	f := newFakeUnix()
	f.files[cursorBin] = 0o755
	f.exes = map[string][]string{"cursor": {cursorBin}}
	st, _ := blockReconcileUnix(cursor, nil, true, f, f.save)
	delete(f.files, cursorBin)
	if st, res := blockReconcileUnix(nil, st, true, f, f.save); len(res) != 1 || res[0].State != "unblocked" || len(st) != 0 {
		t.Fatalf("%+v %+v", res, st)
	}
}

func TestUnixFailuresAreReportedAndKept(t *testing.T) {
	f := newFakeUnix()
	f.err = errors.New(blockNeedsRoot)
	_, res := blockReconcileUnix(cursor, nil, true, f, f.save)
	if len(res) != 1 || res[0].State != "needs_admin" || res[0].Detail != "Could not block here: "+blockNeedsRoot {
		t.Fatalf("no root: %+v", res)
	}

	f = newFakeUnix()
	f.files[cursorBin] = 0o755
	f.exes = map[string][]string{"cursor": {cursorBin}}
	st, _ := blockReconcileUnix(cursor, nil, true, f, f.save)
	f.chmodErr = errors.New("read-only file system")
	st, res = blockReconcileUnix(nil, st, true, f, f.save)
	if len(res) != 1 || res[0].State != "failed" || st["cursor"].Modes[cursorBin] != 0o755 {
		t.Fatalf("restore failed: %+v %+v", res, st)
	}
	f.chmodErr = nil // fixed: the next pass puts it back
	if st, res = blockReconcileUnix(nil, st, true, f, f.save); len(res) != 1 || res[0].State != "unblocked" || f.files[cursorBin] != 0o755 || len(st) != 0 {
		t.Fatalf("retry: %+v", res)
	}
}

func TestUnixNotFound(t *testing.T) {
	_, res := blockReconcileUnix(cursor, nil, true, newFakeUnix(), nil)
	if len(res) != 1 || res[0].State != "not_found" {
		t.Fatalf("%+v", res)
	}
}

func TestBlockSafeUnixNeverSystemOrSelf(t *testing.T) {
	self, _ := os.Executable()
	for _, p := range []string{"/bin/sh", "/sbin/init", "/usr/sbin/sshd", "/lib/x", "/usr/lib/systemd/systemd",
		"/usr/libexec/x", "/System/Library/x", "/etc/cursor", "relative/cursor", "", "/opt/../bin/cursor", self} {
		if blockSafeUnix(p) {
			t.Errorf("must not touch %q", p)
		}
	}
	for _, p := range []string{cursorBin, "/usr/local/bin/ollama", "/Applications/Cursor.app/Contents/MacOS/Cursor"} {
		if !blockSafeUnix(p) {
			t.Errorf("should allow %q", p)
		}
	}
}

func TestBlockFindUnixActsOnlyOnTheToolsOwnFolder(t *testing.T) {
	on := true
	cat := &collectors.AICatalogue{Enabled: &on, Entries: []collectors.AIEntry{
		{Key: "cursor", Name: "Cursor", Procs: []string{"cursor", "node"}, Paths: map[string][]string{"linux": {"/opt/cursor/cursor"}}},
		{Key: "goose", Name: "Goose", Procs: []string{"goose"}},
	}}
	idx := newAIIndex(cat, "linux", nil)
	ps := []collectors.AIProc{
		{PID: 1, Name: "cursor", Path: "/opt/cursor/cursor"},             // PID 1: never
		{PID: 10, Name: "cursor", Path: "/opt/cursor/cursor"},            // the tool
		{PID: 11, Name: "node", Path: "/opt/cursor/node"},                // its runtime: stopped, file never changed
		{PID: 12, Name: "cursor", Path: ""},                              // kernel thread / unreadable: never
		{PID: 13, Name: "cursor", Path: "/usr/sbin/cursor"},              // system folder: never
		{PID: 14, Name: "goose", Path: "/usr/local/bin/goose"},           // only shares the name: left alone
		{PID: 15, Name: "goose", Path: "/home/a/.local/goose/bin/goose"}, // a folder named after the tool
		{PID: 99, Name: "cursor", Path: "/opt/cursor/cursor"},            // this agent
	}
	f := blockFindUnix(idx, []string{"cursor", "goose"}, ps, 99)
	if !reflect.DeepEqual(f.pids["cursor"], []int{10, 11}) || !reflect.DeepEqual(f.pids["goose"], []int{15}) || f.unsure["goose"] != 1 {
		t.Fatalf("pids %v unsure %v", f.pids, f.unsure)
	}
	for _, p := range f.exes["cursor"] {
		if p != "/opt/cursor/cursor" {
			t.Fatalf("would change %q", p)
		}
	}
	if !reflect.DeepEqual(f.exes["goose"], []string{"/home/a/.local/goose/bin/goose"}) {
		t.Fatalf("goose %v", f.exes["goose"])
	}
}

func TestUnixOriginalIsSavedBeforeAnyChangeAndRunPermissionGoesBeforeStop(t *testing.T) {
	f := newFakeUnix()
	f.files[cursorBin] = 0o755
	f.exes = map[string][]string{"cursor": {cursorBin}}
	f.pids = map[string][]int{"cursor": {42}}
	blockReconcileUnix(cursor, nil, true, f, f.save)
	if len(f.saved) != 1 || f.saved[0]["cursor"].Modes[cursorBin] != 0o755 {
		t.Fatalf("saved %+v", f.saved)
	}
	if !reflect.DeepEqual(f.log, []string{"chmod", "stop"}) {
		t.Fatalf("order %v", f.log)
	}

	// the state cannot be saved: nothing is changed or stopped
	g := newFakeUnix()
	g.files[cursorBin] = 0o755
	g.exes, g.pids = f.exes, f.pids
	g.saveErr = errors.New("disk full")
	st, res := blockReconcileUnix(cursor, nil, true, g, g.save)
	if len(res) != 1 || res[0].State != "failed" || g.files[cursorBin] != 0o755 || len(g.stopped) != 0 || len(st["cursor"].Modes) != 0 {
		t.Fatalf("save failed: %+v %+v mode %o stopped %v", res, st, g.files[cursorBin], g.stopped)
	}
}

func TestUnixFileSharedByTwoToolsIsHeldByOneBlock(t *testing.T) {
	f := newFakeUnix()
	f.files[cursorBin] = 0o755
	f.exes = map[string][]string{"cursor": {cursorBin}, "zcursor": {cursorBin}}
	both := []blockWant{{Key: "cursor"}, {Key: "zcursor"}}
	st, _ := blockReconcileUnix(both, nil, true, f, f.save)
	if len(st["zcursor"].Modes) != 0 || st["cursor"].Modes[cursorBin] != 0o755 {
		t.Fatalf("%+v", st)
	}
	// cursor approved again: its file runs again, then zcursor (still rejected) takes it over with the right original
	st, _ = blockReconcileUnix([]blockWant{{Key: "zcursor"}}, st, true, f, f.save)
	st, _ = blockReconcileUnix([]blockWant{{Key: "zcursor"}}, st, true, f, f.save)
	if st["zcursor"].Modes[cursorBin] != 0o755 || f.files[cursorBin] != 0o644 {
		t.Fatalf("%+v mode %o", st, f.files[cursorBin])
	}
	st, _ = blockReconcileUnix(nil, st, true, f, f.save)
	if f.files[cursorBin] != 0o755 || len(st) != 0 {
		t.Fatalf("restored %o %+v", f.files[cursorBin], st)
	}
}

func TestUnixNameOnlyMatchIsReportedNotTouched(t *testing.T) {
	f := newFakeUnix()
	f.unsure = map[string]int{"cursor": 1}
	_, res := blockReconcileUnix(cursor, nil, true, f, f.save)
	if len(res) != 1 || res[0].State != "not_found" || res[0].Detail != blockUnsure {
		t.Fatalf("%+v", res)
	}
}

func TestUnixCaseMattersOnLinux(t *testing.T) {
	if got := blockUniqExact([]string{"/opt/Tool/x", "/opt/tool/x", "/opt/tool/x"}); len(got) != 2 {
		t.Fatalf("%v", got)
	}
}
