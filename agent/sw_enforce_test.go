package main

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"

	"avaagent/collectors"
)

// Slack recorded in its install folder; a program elsewhere that only shares its name; a system folder.
func swFixture() (dir, own, other, sysDir string) {
	if runtime.GOOS == "windows" {
		return `C:\Program Files\Slack`, `C:\Program Files\Slack\app-4.41\slack.exe`, `C:\Users\a\Downloads\slack.exe`,
			`C:\Windows\System32`
	}
	return "/opt/slack", "/opt/slack/bin/slack", "/home/a/slack", "/usr/sbin"
}

func swTargetJSON(locs ...string) string {
	return swTargetJSONFor("Slack", "Slack Technologies", locs...)
}

func swTargetJSONFor(name, publisher string, locs ...string) string {
	b, _ := json.Marshal(swTarget{Type: "software", Name: name, Publisher: publisher, Locations: locs})
	return string(b)
}

func swEnv(f *actionFake, pub ed25519.PublicKey, list []sw, files []string) *actionEnv {
	env := f.env(pub, nil)
	env.software = func() []sw { return list }
	env.dirFiles = func(string) []string { return files }
	return env
}

func swAction(kind, target string) aiAction {
	return aiAction{ID: 9, Kind: kind, Type: "software", Key: "slack|slack technologies", Name: "Slack", AssetID: 5,
		Target: target, ExpiresAt: "2026-12-22T10:00:00Z"}
}

func TestSoftwareStopActsOnlyInTheRecordedFolder(t *testing.T) {
	pub, priv := actionKeys(t)
	dir, own, other, _ := swFixture()
	list := []sw{{Name: "Slack", Publisher: "Slack Technologies", InstallLocation: dir}}
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "slack", Path: own}, {PID: 200, Name: "slack", Path: other}}}
	r := actionDo(signed(priv, swAction("stop", swTargetJSON(dir)), "tokhash"), swEnv(f, pub, list, []string{own}))
	if r.State != "done" || !reflect.DeepEqual(f.stopped, []int{100}) || r.Stopped != 1 || !r.Notice {
		t.Fatalf("result %+v stopped %v", r, f.stopped)
	}
}

func TestSoftwarePreviewListsExactlyWhatWouldBeTouched(t *testing.T) {
	pub, priv := actionKeys(t)
	dir, own, other, _ := swFixture()
	list := []sw{{Name: "slack", Publisher: "SLACK technologies", InstallLocation: dir + string(rune('/'))}}
	if runtime.GOOS == "windows" {
		list[0].InstallLocation = `c:\program files\slack\` // case and a trailing separator do not matter on Windows
	}
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "slack", Path: own}, {PID: 200, Name: "slack", Path: other}}}
	env := swEnv(f, pub, list, []string{own})
	env.privileged = false
	r := actionDo(signed(priv, swAction("preview", swTargetJSON(dir)), "tokhash"), env)
	if r.State != "done" || len(f.stopped) != 0 || !reflect.DeepEqual(r.Files, []string{own}) ||
		!reflect.DeepEqual(r.Processes, []actionProc{{PID: 100, Path: own}}) {
		t.Fatalf("result %+v", r)
	}
}

func TestSoftwareChangedSinceRecordedDoesNothing(t *testing.T) {
	pub, priv := actionKeys(t)
	dir, own, _, _ := swFixture()
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "slack", Path: own}}}
	for name, list := range map[string][]sw{
		"removed":         {{Name: "Other", InstallLocation: dir}},
		"other publisher": {{Name: "Slack", Publisher: "Someone", InstallLocation: dir}},
		"moved":           {{Name: "Slack", Publisher: "Slack Technologies", InstallLocation: dir + "2"}},
	} {
		r := actionDo(signed(priv, swAction("stop", swTargetJSON(dir)), "tokhash"), swEnv(f, pub, list, []string{own}))
		if r.State != "changed" || len(f.stopped) != 0 {
			t.Fatalf("%s: %+v", name, r)
		}
	}
}

func TestSoftwareNeverActsInASystemOrSharedFolder(t *testing.T) {
	pub, priv := actionKeys(t)
	_, _, _, sysDir := swFixture()
	shared, user, device := "/opt", "/home/a", "//srv/share/app"
	if runtime.GOOS == "windows" {
		shared, user, device = `C:\Program Files`, `C:\Users\a\AppData\Local`, `\\?\C:\Windows\System32`
	}
	for _, d := range []string{sysDir, shared, user, device, "relative/dir"} {
		list := []sw{{Name: "Slack", Publisher: "Slack Technologies", InstallLocation: d}}
		f := &actionFake{}
		r := actionDo(signed(priv, swAction("stop", swTargetJSON(d)), "tokhash"), swEnv(f, pub, list, nil))
		if r.State != "refused" || len(f.stopped) != 0 {
			t.Fatalf("%s: %+v", d, r)
		}
	}
}

func TestSoftwareBlockEntriesMustBeSigned(t *testing.T) {
	pub, priv := actionKeys(t)
	dir, _, _, _ := swFixture()
	w := swWant{Key: "sw-1", Name: "Slack", Mode: blockDenyRun, Target: swTargetJSON(dir), AssetID: 5}
	w.Sig = base64.StdEncoding.EncodeToString(ed25519.Sign(priv, swBlockMessage(w, "tokhash")))
	if ts, err := swVerifyAll([]swWant{w}, pub, "tokhash"); err != nil || ts["sw-1"].Locations[0] != dir {
		t.Fatalf("good entry: %v", err)
	}
	bad := w
	bad.Target = swTargetJSON(`C:\Windows`)
	if _, err := swVerifyAll([]swWant{w, bad}, pub, "tokhash"); err == nil {
		t.Fatal("a changed folder list must stop the whole pass")
	}
	if _, err := swVerifyAll([]swWant{w}, pub, "another-agent"); err == nil {
		t.Fatal("another agent's entry must be refused")
	}
	if ts, err := swVerifyAll(nil, nil, "tokhash"); err != nil || len(ts) != 0 {
		t.Fatal("an empty list (allow everything again) needs no key")
	}
}

func TestSoftwareKeepStoppedFindsOwnProgramsOnly(t *testing.T) {
	dir, own, other, _ := swFixture()
	ts := map[string]swTarget{"sw-1": {Type: "software", Name: "Slack", Publisher: "Slack Technologies", Locations: []string{dir}}}
	list := []sw{{Name: "Slack", Publisher: "Slack Technologies", InstallLocation: dir}}
	ps := []collectors.AIProc{{PID: 100, Path: own}, {PID: 200, Path: other}}
	exes, pids := swFind(ts, []string{"sw-1", "sw-unknown"}, ps, list, func(string) []string { return []string{own} })
	if !reflect.DeepEqual(pids["sw-1"], []int{100}) || !reflect.DeepEqual(exes["sw-1"], []string{own}) || len(pids["sw-unknown"]) != 0 {
		t.Fatalf("exes %v pids %v", exes, pids)
	}
	if exes, pids := swFind(ts, []string{"sw-1"}, ps, nil, func(string) []string { return []string{own} }); len(exes)+len(pids) != 0 {
		t.Fatal("gone from the software list: nothing found")
	}
	b := swWinBlocker{ts: ts}
	if !b.own("sw-1", own) || b.own("sw-1", other) {
		t.Fatal("own = inside the recorded folder only")
	}
}

func TestSoftwareEveryRecordedFolderMustStillBeThere(t *testing.T) {
	pub, priv := actionKeys(t)
	dir, own, _, _ := swFixture()
	planted := dir + "-other"
	// the PC lists only the real folder now: a second recorded (planted) folder must not be acted on with it
	list := []sw{{Name: "Slack", Publisher: "Slack Technologies", InstallLocation: dir}}
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "slack", Path: own}}}
	r := actionDo(signed(priv, swAction("stop", swTargetJSON(dir, planted)), "tokhash"), swEnv(f, pub, list, []string{own}))
	if r.State != "changed" || len(f.stopped) != 0 {
		t.Fatalf("result %+v", r)
	}
}

func TestSoftwareNeverActsThroughALinkAboveTheFolder(t *testing.T) {
	pub, priv := actionKeys(t)
	real := t.TempDir()
	app := filepath.Join(real, "App")
	if err := os.MkdirAll(app, 0o755); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(t.TempDir(), "via")
	var err error
	if runtime.GOOS == "windows" {
		err = exec.Command("cmd", "/c", "mklink", "/J", link, real).Run() // a junction, as a user can make one
	} else {
		err = os.Symlink(real, link)
	}
	if err != nil {
		t.Skip("cannot make a link here:", err)
	}
	d := filepath.Join(link, "App")
	list := []sw{{Name: "Slack", Publisher: "Slack Technologies", InstallLocation: d}}
	f := &actionFake{}
	r := actionDo(signed(priv, swAction("stop", swTargetJSON(d)), "tokhash"), swEnv(f, pub, list, nil))
	if r.State != "refused" || !strings.Contains(r.Detail, "link") || len(f.stopped) != 0 {
		t.Fatalf("%+v", r)
	}
}

// A PC that moved from the agentless login to the agent takes over that login's keep-stopped changes, only inside
// the item's own folders, keeping the mode from before (octal, setuid turned into the agent's form).
func TestSoftwareAgentTakesOverAgentlessChanges(t *testing.T) {
	dir := t.TempDir()
	loc := filepath.Join(dir, "Lab App")
	_ = os.MkdirAll(loc, 0o755)
	own := filepath.Join(loc, "lab.exe")
	_ = os.WriteFile(own, []byte("x"), 0o644)
	outside := filepath.Join(dir, "other.exe")
	_ = os.WriteFile(outside, []byte("x"), 0o644)
	if real, err := filepath.EvalSymlinks(own); err == nil && real != own {
		t.Skip("temp folder is behind a link here")
	}
	ts := map[string]swTarget{"sw-1": {Locations: []string{loc}}}
	var in []string
	if runtime.GOOS == "windows" {
		in = []string{own, outside, filepath.Join(loc, "..", "other.exe")}
	} else {
		in = []string{own + ":4755", outside + ":755", own + "x:abc", "nocolon"}
	}
	ts["sw-1"] = swTarget{Locations: []string{loc}, Inherit: in}
	applied := map[string]blockApplied{}
	if n := swInherit(runtime.GOOS, applied, ts); n != 1 {
		t.Fatalf("took %d: %+v", n, applied)
	}
	a := applied["sw-1"]
	if a.State != "blocked" || len(a.Programs) != 0 {
		t.Fatalf("%+v", a)
	}
	if runtime.GOOS == "windows" {
		if len(a.Denied) != 1 || a.Denied[0] != own {
			t.Fatalf("%+v", a)
		}
	} else if a.Modes[own] != uint32(0o755|fs.ModeSetuid) || len(a.Modes) != 1 {
		t.Fatalf("%+v", a)
	}
	// the agent's own record wins; nothing taken twice
	if n := swInherit(runtime.GOOS, applied, ts); n != 0 {
		t.Fatalf("taken again: %d", n)
	}
}
