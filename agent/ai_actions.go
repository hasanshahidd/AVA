// One-time actions on a rejected software item or AI tool (agent 1.5.4): "stop" now, or a check-only "preview" that
// lists exactly the processes stop would end and the program files keep-stopped would act on.
//
// The job poll carries "sw_actions" (only to 1.5.4+; older agents never get it) and "action_key", the server's
// Ed25519 public key. The first key seen is kept next to agent.json (action-key) and never replaced by a poll. An
// action runs only when its signature over
//
//	caiva-sw-action-v1|<id>|<sha256 hex of this agent's token>|<asset id>|<kind>|<type>|<key>|<sha256 hex of target>|<expires_at>
//
// checks out with the kept key, it is meant for this agent's token, it has not expired and its id was not run before
// (ids are kept 7 days in ai-actions.json with their result; a resent id gets its stored result again, never a rerun).
//
// type "ai": stop ends only processes that run from the tool's own folder (actionOwnFolder): a program that only shares
// the tool's name is left alone and counted as "unsure". type "software": target is this PC's own recorded item (its
// install folders / packages, sw_enforce.go); it must still be in this PC's software list as recorded ("changed"
// otherwise), and only processes whose program file is inside those folders or belongs to that package are stopped.
// Never this agent, the operating system or a security tool (actionProtected). Without administrator / root rights
// nothing runs and the result is "needs_admin". When something was stopped, the person at the PC gets a short notice
// (ai_notice.go). Results go to /api/agents/sw-action-results.
package main

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"avaagent/collectors"
)

const (
	actionCheckAfter = 3 * time.Second
	actionKeep       = 7 * 24 * time.Hour
	actionNeedsAdmin = "needs admin: the CAIVA agent must run as administrator (Windows: LocalSystem) or root to stop programs. Reinstall it with the CAIVA installer."
)

type aiAction struct {
	ID        int    `json:"id"`
	Kind      string `json:"kind"`
	Type      string `json:"type"` // ai | software
	Key       string `json:"key"`
	Target    string `json:"target"` // JSON text, signed through its SHA-256
	Name      string `json:"name"`
	AssetID   int    `json:"asset_id"`
	ExpiresAt string `json:"expires_at"`
	Sig       string `json:"sig"`
}

type actionResult struct {
	ID           int          `json:"id"`
	State        string       `json:"state"` // done | partly | not_found | changed | refused | needs_admin | not_supported | failed
	Detail       string       `json:"detail,omitempty"`
	Programs     []string     `json:"programs,omitempty"` // file names only
	Stopped      int          `json:"stopped"`
	StillRunning int          `json:"still_running"`
	Privileged   bool         `json:"privileged"`
	Notice       bool         `json:"notice"`
	Files        []string     `json:"files,omitempty"`         // preview only: the exact program files (full paths)
	Processes    []actionProc `json:"processes,omitempty"`     // preview only: the exact processes stop would end
	Uninstall    string       `json:"uninstall,omitempty"`     // software: the exact uninstall command (preview, uninstall)
	UninstallWhy string       `json:"uninstall_why,omitempty"` // preview: why it cannot be uninstalled here
	ExitCode     *int         `json:"exit_code,omitempty"`     // uninstall: the uninstaller's exit code
}

type actionProc struct {
	PID  int    `json:"pid"`
	Path string `json:"path"`
}

// actionEnv is everything an action touches (tests use fakes).
type actionEnv struct {
	now        time.Time
	tokenHash  string
	pub        ed25519.PublicKey
	privileged bool
	idx        *aiIndex // nil: the catalogue is not available
	procs      func() ([]collectors.AIProc, error)
	software   func() []sw                        // this PC's software list, read now
	pkgFiles   func(pkg string) ([]string, error) // a Linux package's program files
	dirFiles   func(dir string) []string          // program files inside an install folder
	stop       func(pids []int)
	notify     func(name string) bool
}

type actionDone struct {
	At     int64        `json:"at"`
	Result actionResult `json:"result"`
}

func actionMessage(a aiAction, tokenHash string) []byte {
	sum := sha256.Sum256([]byte(a.Target))
	return []byte(strings.Join([]string{"caiva-sw-action-v1", strconv.Itoa(a.ID), tokenHash, strconv.Itoa(a.AssetID),
		a.Kind, a.Type, a.Key, hex.EncodeToString(sum[:]), a.ExpiresAt}, "|"))
}

// actionVerify: "" when the action may run here, else why not.
func actionVerify(a aiAction, env *actionEnv) string {
	if len(env.pub) != ed25519.PublicKeySize {
		return "no signing key from the server yet"
	}
	sig, err := base64.StdEncoding.DecodeString(a.Sig)
	if err != nil || !ed25519.Verify(env.pub, actionMessage(a, env.tokenHash), sig) {
		return "the signature does not check out (or the action is for another PC)"
	}
	exp, err := time.Parse(time.RFC3339, a.ExpiresAt)
	if err != nil || !env.now.Before(exp) {
		return "the action has expired"
	}
	return ""
}

// actionProtected: never acted on, whatever matched: security tools and this agent's own family.
var actionProtectedNames = map[string]bool{"msmpeng": true, "mssense": true, "sensecnc": true, "nissrv": true,
	"csfalconservice": true, "csfalconcontainer": true, "falcond": true, "sentinelagent": true, "sentinelone": true,
	"cylancesvc": true, "cb": true, "repmgr": true, "xagt": true, "taniumclient": true, "elastic-agent": true,
	"elastic-endpoint": true, "wdavdaemon": true, "ava-agent": true, "avaagent": true, "ava-swagent": true}

func actionProtected(exe string) bool {
	if actionProtectedNames[collectors.ProcName(exe)] {
		return true
	}
	self, err := os.Executable()
	return err == nil && strings.EqualFold(filepath.Clean(self), filepath.Clean(exe))
}

// actionMatch: the tool's running processes from its own folder; unsure counts those that only share its name.
func actionMatch(idx *aiIndex, key string, ps []collectors.AIProc, self int) (match []collectors.AIProc, unsure int) {
	for _, p := range ps {
		if p.PID <= 4 || p.PID == self || p.Path == "" || !blockSafe(p.Path) || actionProtected(p.Path) {
			continue
		}
		if !aiHasStr(idx.procKeys(p), key) {
			continue
		}
		if !actionOwnFolder(idx, key, p.Path) {
			unsure++
			continue
		}
		match = append(match, p)
	}
	return match, unsure
}

// actionOwnFolder (stricter than blockOwnFolder): the program is inside one of the tool's catalogue install locations,
// or a folder of its path is named exactly like the tool (key or name, "X.app" counts as "X"). A folder that only
// contains the name ("ollama-notes") does not count.
func actionOwnFolder(idx *aiIndex, key, exe string) bool {
	norm := aiNormPath(exe)
	for _, loc := range idx.locs[key] {
		if strings.HasPrefix(norm, loc+"/") {
			return true
		}
	}
	e := idx.byKey[key]
	if e == nil || norm == "" {
		return false
	}
	segs := strings.Split(norm, "/")
	for _, s := range segs[:len(segs)-1] {
		if s = strings.TrimSuffix(s, ".app"); s == key || s == strings.ToLower(e.Name) {
			return true
		}
	}
	return false
}

func actionNames(ps []collectors.AIProc) []string {
	seen := map[string]bool{}
	var out []string
	for _, p := range ps {
		if n := blockBase(p.Path); !seen[strings.ToLower(n)] {
			seen[strings.ToLower(n)] = true
			out = append(out, n)
		}
	}
	sort.Strings(out)
	return out
}

// actionTarget: what the action acts on here. match: processes to stop; files: the program files (preview list).
// A non-empty state means it stops there (state, detail).
func actionTarget(a aiAction, env *actionEnv, ps []collectors.AIProc) (match []collectors.AIProc, files []string, unsure int, state, detail string) {
	if a.Type == "software" {
		t, err := swParse(a.Target)
		if err != nil {
			return nil, nil, 0, "failed", "The target sent by the server cannot be read: " + err.Error()
		}
		return swResolve(t, env, ps)
	}
	if env.idx == nil || env.idx.byKey[a.Key] == nil {
		return nil, nil, 0, "failed", "The AI catalogue is not available on this PC (AI discovery may be off)."
	}
	match, unsure = actionMatch(env.idx, a.Key, ps, os.Getpid())
	for _, o := range env.idx.installPaths {
		if o.key == a.Key {
			files = append(files, blockInstallExes(o.Path, env.idx.byKey[a.Key])...)
		}
	}
	return match, blockUniq(files), unsure, "", ""
}

// actionDo runs one verified action and says what happened.
func actionDo(a aiAction, env *actionEnv) actionResult {
	r := actionResult{ID: a.ID, Privileged: env.privileged}
	if why := actionVerify(a, env); why != "" {
		r.State, r.Detail = "refused", "Not run: "+why+"."
		return r
	}
	if (a.Kind != "stop" && a.Kind != "preview" && !(a.Kind == "uninstall" && a.Type == "software")) ||
		(a.Type != "ai" && a.Type != "software") {
		r.State, r.Detail = "not_supported", "This agent does not know the action "+strconv.Quote(a.Type+" "+a.Kind)+"."
		return r
	}
	if a.Kind != "preview" && !env.privileged {
		r.State, r.Detail = "needs_admin", actionNeedsAdmin
		return r
	}
	if a.Kind == "uninstall" {
		return swUninstallDo(a, env, r)
	}
	ps, err := env.procs()
	if err != nil {
		r.State, r.Detail = "failed", "Could not list the running programs: "+err.Error()
		return r
	}
	match, files, unsure, state, detail := actionTarget(a, env, ps)
	if state != "" {
		r.State, r.Detail = state, detail
		return r
	}
	r.Programs = actionNames(match)
	if a.Kind == "preview" {
		r.State, r.Files = "done", files
		for _, p := range match {
			r.Processes = append(r.Processes, actionProc{PID: p.PID, Path: p.Path})
		}
		r.Detail = fmt.Sprintf("Stop would end %d running program(s); keep stopped would act on %d program file(s). Nothing was changed.",
			len(match), len(files))
		if unsure > 0 {
			r.Detail += fmt.Sprintf(" %d more only share its name and would be left alone.", unsure)
		}
		if a.Type == "software" {
			if t, err := swParse(a.Target); err == nil {
				r.Uninstall, r.UninstallWhy = swUninstallPreview(t)
			}
		}
		return r
	}
	if len(match) == 0 {
		r.State, r.Detail = "not_found", "Not running on this PC now."
		if unsure > 0 {
			r.Detail = blockUnsure
		}
		return r
	}
	pids := make([]int, 0, len(match))
	for _, p := range match {
		pids = append(pids, p.PID)
	}
	env.stop(pids)
	if after, err := env.procs(); err == nil {
		left, _, _, _, _ := actionTarget(a, env, after)
		gone := map[int]bool{}
		for _, p := range left {
			gone[p.PID] = true
		}
		for _, pid := range pids {
			if gone[pid] {
				r.StillRunning++
			}
		}
	}
	r.Stopped = len(pids) - r.StillRunning
	switch {
	case r.StillRunning == 0:
		r.State = "done"
	case r.Stopped > 0:
		r.State, r.Detail = "partly", fmt.Sprintf("%d of %d programs are still running.", r.StillRunning, len(pids))
	default:
		r.State, r.Detail = "failed", "The programs could not be stopped."
	}
	if r.Stopped > 0 {
		r.Notice = env.notify(a.Name)
	}
	return r
}

// actionsRun handles one poll's actions: verify, run (or resend a stored result), post, remember.
func actionsRun(apiToken string, actions []aiAction, serverKey string) {
	pub, err := actionKey(serverKey)
	if err != nil {
		fmt.Fprintln(os.Stderr, "Software actions:", err)
	}
	done, err := actionLoad()
	if err != nil {
		fmt.Fprintln(os.Stderr, "Software actions: nothing run:", err) // without the done list a replay could not be told
		return
	}
	sum := sha256.Sum256([]byte(apiToken))
	env := &actionEnv{now: time.Now(), tokenHash: hex.EncodeToString(sum[:]), pub: pub,
		privileged: agentPrivileged(), procs: blockProcs, stop: actionStop, notify: aiNotice,
		software: swSoftwareOnce(), pkgFiles: swPackageFiles, dirFiles: swDirFiles}
	var results []actionResult
	for _, a := range actions {
		if d, ok := done[a.ID]; ok {
			results = append(results, d.Result) // already run: report it again, never run it twice
			continue
		}
		if env.idx == nil && a.Type == "ai" && actionVerify(a, env) == "" && (a.Kind == "stop" || a.Kind == "preview") {
			ctx, cancel := context.WithTimeout(context.Background(), aiSweepTimeout)
			if cat := aiLoadCatalogue(ctx, apiToken); cat.On() {
				env.idx = newAIIndex(cat, runtime.GOOS, aiHomes(runtime.GOOS))
			}
			cancel()
		}
		if a.Kind == "uninstall" && actionVerify(a, env) == "" {
			// never run twice: if the agent stops while the uninstaller runs, this is what goes back
			done[a.ID] = actionDone{At: env.now.Unix(), Result: actionResult{ID: a.ID, State: "failed",
				Privileged: env.privileged, Detail: "The agent stopped while the uninstaller ran, so the result is not " +
					"known. Look at the PC's software list after its next read."}}
			if err := actionSave(done); err != nil {
				fmt.Fprintln(os.Stderr, "Software actions: uninstall not run, state not saved:", err)
				continue
			}
		}
		r := actionDo(a, env)
		// a refused id may still come with a good signature later (e.g. after the key arrives); an uninstall's own
		// "refused" replaces its started marker
		if r.State != "refused" || a.Kind == "uninstall" {
			done[a.ID] = actionDone{At: env.now.Unix(), Result: r}
			if err := actionSave(done); err != nil {
				fmt.Fprintln(os.Stderr, "Software actions: state not saved:", err)
			}
		}
		fmt.Printf("Software action %d %s %s %s: %s %s\n", a.ID, a.Kind, a.Type, a.Key, r.State, r.Detail)
		results = append(results, r)
	}
	if len(results) == 0 {
		return
	}
	if _, code, err := post(base()+"/api/agents/sw-action-results", apiToken, map[string]any{"results": results}); err != nil || code != 200 {
		fmt.Fprintf(os.Stderr, "Software actions: results not sent (%d %v); the server sends them again and the stored result goes back\n", code, err)
	}
}

var actionsRunning atomic.Bool

// actionsStart runs actionsRun in the background unless one is still running (a stop can wait a few seconds).
func actionsStart(apiToken string, actions []aiAction, serverKey string) {
	if len(actions) == 0 || !actionsRunning.CompareAndSwap(false, true) {
		return
	}
	go func() {
		defer actionsRunning.Store(false)
		defer func() {
			if r := recover(); r != nil {
				fmt.Fprintln(os.Stderr, "Software actions: panic:", r)
			}
		}()
		actionsRun(apiToken, actions, serverKey)
	}()
}

// ─── state next to agent.json ────────────────────────────────────────────────

func actionKeyPath() string   { return filepath.Join(filepath.Dir(statePath()), "action-key") }
func actionStatePath() string { return filepath.Join(filepath.Dir(statePath()), "sw-actions.json") }

// actionKey: the kept public key; the first one the server sends is kept (trust on first use). A different key from
// the server later is not taken: actions signed with it are refused until someone removes the file on purpose.
func actionKey(serverKey string) (ed25519.PublicKey, error) {
	if b, err := os.ReadFile(actionKeyPath()); err == nil {
		k, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(b)))
		if err != nil || len(k) != ed25519.PublicKeySize {
			return nil, fmt.Errorf("%s is damaged", actionKeyPath())
		}
		if serverKey != "" && strings.TrimSpace(string(b)) != serverKey {
			return k, errors.New("the server sent a different signing key; the kept one is used")
		}
		return k, nil
	} else if !errors.Is(err, fs.ErrNotExist) {
		return nil, err
	}
	k, err := base64.StdEncoding.DecodeString(serverKey)
	if err != nil || len(k) != ed25519.PublicKeySize {
		return nil, errors.New("no valid signing key from the server")
	}
	_ = os.MkdirAll(filepath.Dir(actionKeyPath()), 0o700)
	if err := os.WriteFile(actionKeyPath(), []byte(serverKey), 0o600); err != nil {
		return nil, err
	}
	return k, nil
}

func actionLoad() (map[int]actionDone, error) {
	m := map[int]actionDone{}
	b, err := os.ReadFile(actionStatePath())
	if errors.Is(err, fs.ErrNotExist) {
		return m, nil
	}
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(b, &m); err != nil {
		return nil, fmt.Errorf("%s is damaged: %w", actionStatePath(), err)
	}
	return m, nil
}

func actionSave(m map[int]actionDone) error {
	cut := time.Now().Add(-actionKeep).Unix()
	for id, d := range m {
		if d.At < cut {
			delete(m, id) // older than any action's expiry: a replay is refused as expired anyway
		}
	}
	b, err := json.Marshal(m)
	if err != nil {
		return err
	}
	_ = os.MkdirAll(filepath.Dir(actionStatePath()), 0o700)
	tmp := actionStatePath() + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, actionStatePath())
}
