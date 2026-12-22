package main

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"reflect"
	"runtime"
	"testing"
	"time"

	"avaagent/collectors"
)

// a catalogue tool installed in its own folder, and a program elsewhere that only shares its name
func actionFixture() (idx *aiIndex, own, other string) {
	on := true
	own, other, loc := "/opt/cursor/cursor", "/usr/local/bin/cursor", "/opt/cursor/cursor"
	if runtime.GOOS == "windows" {
		own, other, loc = `C:\Program Files\Cursor\Cursor.exe`, `D:\tools\cursor.exe`, `C:\Program Files\Cursor\Cursor.exe`
	}
	cat := &collectors.AICatalogue{Enabled: &on, Entries: []collectors.AIEntry{
		{Key: "cursor", Name: "Cursor", Procs: []string{"cursor"}, Paths: map[string][]string{aiOSKey(runtime.GOOS): {loc}}}}}
	return newAIIndex(cat, runtime.GOOS, nil), own, other
}

type actionFake struct {
	procs    []collectors.AIProc
	stopped  []int
	survive  map[int]bool
	notified []string
	listErr  error
}

func (f *actionFake) env(pub ed25519.PublicKey, idx *aiIndex) *actionEnv {
	return &actionEnv{now: time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC), tokenHash: "tokhash", pub: pub,
		privileged: true, idx: idx,
		procs: func() ([]collectors.AIProc, error) {
			if f.listErr != nil {
				return nil, f.listErr
			}
			if len(f.stopped) == 0 {
				return f.procs, nil
			}
			var left []collectors.AIProc
			for _, p := range f.procs {
				if f.survive[p.PID] {
					left = append(left, p)
				}
			}
			return left, nil
		},
		stop:   func(p []int) { f.stopped = append(f.stopped, p...) },
		notify: func(n string) bool { f.notified = append(f.notified, n); return true }}
}

func signed(priv ed25519.PrivateKey, a aiAction, tokenHash string) aiAction {
	a.Sig = base64.StdEncoding.EncodeToString(ed25519.Sign(priv, actionMessage(a, tokenHash)))
	return a
}

func actionKeys(t *testing.T) (ed25519.PublicKey, ed25519.PrivateKey) {
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	return pub, priv
}

var stopCursor = aiAction{ID: 7, Kind: "stop", Type: "ai", Key: "cursor", Name: "Cursor", AssetID: 5, ExpiresAt: "2026-12-22T10:00:00Z"}

func TestActionMessageMatchesTheServer(t *testing.T) {
	// backend software_enforce/signing.action_message builds exactly this text (target "" -> sha256 of nothing)
	got := string(actionMessage(stopCursor, "abc"))
	if got != "caiva-sw-action-v1|7|abc|5|stop|ai|cursor|e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855|2026-12-22T10:00:00Z" {
		t.Fatalf("message %q", got)
	}
}

func TestActionRefusedUnlessSignedForThisAgentAndCurrent(t *testing.T) {
	pub, priv := actionKeys(t)
	_, other := actionKeys(t)
	idx, own, _ := actionFixture()
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "cursor", Path: own}}}
	cases := map[string]aiAction{
		"another key":   signed(other, stopCursor, "tokhash"),
		"another agent": signed(priv, stopCursor, "someone-else"),
		"changed kind":  func() aiAction { a := signed(priv, stopCursor, "tokhash"); a.Kind = "preview"; return a }(),
		"changed target": func() aiAction {
			a := signed(priv, stopCursor, "tokhash")
			a.Target = `{"type":"software"}`
			return a
		}(),
		"expired": signed(priv, func() aiAction { a := stopCursor; a.ExpiresAt = "2026-12-21T09:59:59Z"; return a }(),
			"tokhash"),
		"no signature": stopCursor,
	}
	for name, a := range cases {
		r := actionDo(a, f.env(pub, idx))
		if r.State != "refused" || len(f.stopped) != 0 {
			t.Fatalf("%s: %+v stopped %v", name, r, f.stopped)
		}
	}
	if r := actionDo(signed(priv, stopCursor, "tokhash"), f.env(nil, idx)); r.State != "refused" {
		t.Fatalf("no key kept: %+v", r)
	}
}

func TestActionStopsOnlyTheToolsOwnProgramsAndTellsTheUser(t *testing.T) {
	pub, priv := actionKeys(t)
	idx, own, other := actionFixture()
	f := &actionFake{procs: []collectors.AIProc{
		{PID: 100, Name: "cursor", Path: own},
		{PID: 101, Name: "cursor", Path: own},
		{PID: 200, Name: "cursor", Path: other}, // only shares the name: never stopped
		{PID: 300, Name: "cursor", Path: ""},    // unreadable path: never stopped
	}}
	r := actionDo(signed(priv, stopCursor, "tokhash"), f.env(pub, idx))
	if !reflect.DeepEqual(f.stopped, []int{100, 101}) {
		t.Fatalf("stopped %v", f.stopped)
	}
	if r.State != "done" || r.Stopped != 2 || r.StillRunning != 0 || !r.Notice || !reflect.DeepEqual(f.notified, []string{"Cursor"}) {
		t.Fatalf("result %+v notified %v", r, f.notified)
	}
	if len(r.Programs) != 1 || r.Programs[0] != blockBase(own) {
		t.Fatalf("programs %v (file names only)", r.Programs)
	}
}

func TestActionPartlyWhenAProgramSurvives(t *testing.T) {
	pub, priv := actionKeys(t)
	idx, own, _ := actionFixture()
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "cursor", Path: own}, {PID: 101, Name: "cursor", Path: own}},
		survive: map[int]bool{101: true}}
	r := actionDo(signed(priv, stopCursor, "tokhash"), f.env(pub, idx))
	if r.State != "partly" || r.Stopped != 1 || r.StillRunning != 1 {
		t.Fatalf("result %+v", r)
	}
}

func TestActionNameOnlyMatchIsNotFoundAndLeftAlone(t *testing.T) {
	pub, priv := actionKeys(t)
	idx, _, other := actionFixture()
	f := &actionFake{procs: []collectors.AIProc{{PID: 200, Name: "cursor", Path: other}}}
	r := actionDo(signed(priv, stopCursor, "tokhash"), f.env(pub, idx))
	if r.State != "not_found" || r.Detail != blockUnsure || len(f.stopped) != 0 || len(f.notified) != 0 {
		t.Fatalf("result %+v stopped %v", r, f.stopped)
	}
}

func TestActionPreviewChangesNothing(t *testing.T) {
	pub, priv := actionKeys(t)
	idx, own, other := actionFixture()
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "cursor", Path: own}, {PID: 200, Name: "cursor", Path: other}}}
	a := stopCursor
	a.Kind = "preview"
	env := f.env(pub, idx)
	env.privileged = false // a preview only reads
	r := actionDo(signed(priv, a, "tokhash"), env)
	if r.State != "done" || len(f.stopped) != 0 || len(f.notified) != 0 || len(r.Programs) != 1 {
		t.Fatalf("result %+v stopped %v", r, f.stopped)
	}
}

func TestActionNeedsAdminAndUnknownKinds(t *testing.T) {
	pub, priv := actionKeys(t)
	idx, own, _ := actionFixture()
	f := &actionFake{procs: []collectors.AIProc{{PID: 100, Name: "cursor", Path: own}}}
	env := f.env(pub, idx)
	env.privileged = false
	if r := actionDo(signed(priv, stopCursor, "tokhash"), env); r.State != "needs_admin" || r.Privileged || len(f.stopped) != 0 {
		t.Fatalf("not admin: %+v", r)
	}
	a := stopCursor
	a.Kind = "uninstall"
	if r := actionDo(signed(priv, a, "tokhash"), f.env(pub, idx)); r.State != "not_supported" || len(f.stopped) != 0 {
		t.Fatalf("unknown kind: %+v", r)
	}
	f.listErr = errors.New("boom")
	if r := actionDo(signed(priv, stopCursor, "tokhash"), f.env(pub, idx)); r.State != "failed" {
		t.Fatalf("list error: %+v", r)
	}
}

func TestActionOwnFolderIsExact(t *testing.T) {
	idx, own, _ := actionFixture()
	near := "/home/a/cursor-notes/cursor"
	named := "/home/a/Cursor/cursor"
	if runtime.GOOS == "windows" {
		near, named = `C:\Users\a\cursor-notes\cursor.exe`, `C:\Users\a\Cursor\cursor.exe`
	}
	if !actionOwnFolder(idx, "cursor", own) || !actionOwnFolder(idx, "cursor", named) {
		t.Fatal("install folder and a folder named like the tool count")
	}
	if actionOwnFolder(idx, "cursor", near) {
		t.Fatal("a folder that only contains the name must not count")
	}
}

func TestActionNeverTouchesProtectedPrograms(t *testing.T) {
	if !actionProtected("/opt/x/MsMpEng.exe") || !actionProtected(`C:\Program Files\CrowdStrike\CSFalconService.exe`) {
		t.Fatal("security tools must be protected")
	}
	if actionProtected("/opt/cursor/cursor") {
		t.Fatal("an AI tool is not protected")
	}
}

func TestOlderJobShapeIgnoresActions(t *testing.T) {
	// a 1.5.3-shaped decoder (no sw_actions / sw_block fields) must accept a 1.5.4 poll unchanged
	var old struct {
		AiBlock *[]blockWant `json:"ai_block"`
	}
	body := `{"ai_block":[{"key":"cursor","name":"Cursor","mode":"deny_run"}],"sw_actions":[{"id":1}],` +
		`"sw_block":[{"key":"sw-1","target":"{}"}],"action_key":"x"}`
	if err := json.Unmarshal([]byte(body), &old); err != nil || len(*old.AiBlock) != 1 {
		t.Fatalf("old decoder: %v", err)
	}
}
