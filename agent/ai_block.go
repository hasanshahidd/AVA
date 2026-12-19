// Blocking a rejected AI tool on this PC (AI governance gap 5, agent 1.5.0).
//
// The job poll (GET /api/agents/jobs, every 15 s) carries "ai_block": the WHOLE list of AI tools this PC must block
// now. It is absent from an older server or when the server could not read it: then nothing changes here. A tool
// that drops off the list (approved again, "Also block on PCs" unticked, the tenant switch turned off) is unblocked.
//
// Windows: stop the tool's running processes, and add one outbound Windows Firewall block rule per program, all
// named CAIVA-AI-Block-<key>. Unblock deletes the rules of that name. Nothing is ever uninstalled or deleted.
// Programs are the tool's running processes (matched exactly as the AI sweep matches them) plus .exe files named
// like its processes in its catalogue install folders. Linux and macOS (1.5.1, only when the server says the
// "Also block on Linux and Mac" switch is on) stop the processes and remove the execute permission from the tool's
// program files, putting the saved mode back exactly on unblock (ai_block_posix.go).
//
// What was done is kept next to agent.json (ai-block.json, with full program paths: they stay on this PC) and only
// changes are posted to /api/agents/ai-block-results (program FILE names only). A pass runs when the list changes,
// and every 5 minutes while something is blocked, to stop a relaunched tool and cover a newly installed one.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"

	"avaagent/collectors"
)

const (
	blockRulePrefix = "CAIVA-AI-Block-"
	blockEvery      = 5 * time.Minute
	blockWalkDepth  = 3
	blockWalkMax    = 3000
	blockCmdTimeout = 30 * time.Second
)

const (
	blockNotWindows = "Blocking works on Windows PCs only for now. This PC reports the tool but does not block it."
	blockNotFound   = "Not found on this PC: no running program and no program in its install folder."
)

type blockWant struct {
	Key  string `json:"key"`
	Name string `json:"name"`
}

// blockApplied is what this PC did for one key (persisted).
type blockApplied struct {
	State    string            `json:"state"`
	Detail   string            `json:"detail,omitempty"`
	Programs []string          `json:"programs,omitempty"` // full paths: never sent
	Modes    map[string]uint32 `json:"modes,omitempty"`    // Linux/macOS: path -> its mode before the block
}

type blockResult struct {
	Key      string   `json:"key"`
	State    string   `json:"state"`
	Detail   string   `json:"detail,omitempty"`
	Programs []string `json:"programs,omitempty"` // file names only
}

// blocker is everything that touches the PC (tests use a fake).
type blocker interface {
	find(keys []string) (exes map[string][]string, pids map[string][]int, err error)
	kill(pid int) error
	ruleExists(name string) bool
	addRule(name, exe string) error
	delRule(name string) error
}

// blockRuleName: the firewall rule name for a catalogue key (letters, digits, . _ - only).
func blockRuleName(key string) string {
	b := []byte(strings.ToLower(key))
	for i, c := range b {
		if !(c >= 'a' && c <= 'z' || c >= '0' && c <= '9' || c == '.' || c == '_' || c == '-') {
			b[i] = '-'
		}
	}
	return blockRulePrefix + string(b)
}

func blockBase(p string) string {
	if i := strings.LastIndexAny(p, `/\`); i >= 0 {
		return p[i+1:]
	}
	return p
}

func blockNames(paths []string) []string {
	out := make([]string, 0, len(paths))
	for _, p := range paths {
		out = append(out, blockBase(p))
	}
	return out
}

func blockSame(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if !strings.EqualFold(a[i], b[i]) {
			return false
		}
	}
	return true
}

// blockReconcile brings the PC to the wanted list. It returns the new applied state and the changes to report.
func blockReconcile(goos string, want []blockWant, applied map[string]blockApplied, b blocker) (map[string]blockApplied, []blockResult) {
	next := map[string]blockApplied{}
	for k, v := range applied {
		next[k] = v
	}
	var out []blockResult
	report := func(key string, a blockApplied) {
		prev, had := applied[key]
		next[key] = a
		if !had || prev.State != a.State || !blockSame(prev.Programs, a.Programs) || (a.State == "failed" && prev.Detail != a.Detail) {
			out = append(out, blockResult{Key: key, State: a.State, Detail: a.Detail, Programs: blockNames(a.Programs)})
		}
	}
	wanted := map[string]bool{}
	keys := []string{}
	for _, w := range want {
		if w.Key != "" && !wanted[w.Key] {
			wanted[w.Key] = true
			keys = append(keys, w.Key)
		}
	}
	sort.Strings(keys)

	// 1. unblock what is no longer wanted
	old := make([]string, 0, len(applied))
	for k := range applied {
		old = append(old, k)
	}
	sort.Strings(old)
	for _, k := range old {
		if wanted[k] {
			continue
		}
		a := applied[k]
		if goos == "windows" && (a.State == "blocked" || a.State == "failed") {
			name := blockRuleName(k)
			if b.ruleExists(name) {
				if err := b.delRule(name); err != nil {
					report(k, blockApplied{State: "failed", Detail: "Could not remove the block: " + err.Error(), Programs: a.Programs})
					continue
				}
			}
			delete(next, k)
			out = append(out, blockResult{Key: k, State: "unblocked"})
			continue
		}
		delete(next, k) // never blocked here (not supported / not found): nothing to undo
	}
	if len(keys) == 0 {
		return next, out
	}
	if goos != "windows" {
		for _, k := range keys {
			report(k, blockApplied{State: "not_supported", Detail: blockNotWindows})
		}
		return next, out
	}

	// 2. block what is wanted
	exes, pids, err := b.find(keys)
	if err != nil {
		for _, k := range keys {
			report(k, blockApplied{State: "failed", Detail: "Could not list the programs: " + err.Error(), Programs: applied[k].Programs})
		}
		return next, out
	}
	for _, k := range keys {
		for _, pid := range pids[k] {
			_ = b.kill(pid) // a process that already ended is fine; the firewall rule still blocks it
		}
		progs := blockUniq(exes[k])
		prev := applied[k]
		if len(progs) == 0 {
			if prev.State == "blocked" {
				continue // its programs are gone for now; keep the rules until it is unblocked
			}
			report(k, blockApplied{State: "not_found", Detail: blockNotFound})
			continue
		}
		if prev.State == "blocked" && blockSame(prev.Programs, progs) {
			continue
		}
		name := blockRuleName(k)
		var errs []string
		if b.ruleExists(name) {
			if err := b.delRule(name); err != nil {
				errs = append(errs, err.Error())
			}
		}
		added := 0
		if len(errs) == 0 {
			for _, exe := range progs {
				if err := b.addRule(name, exe); err != nil {
					errs = append(errs, blockBase(exe)+": "+err.Error())
					continue
				}
				added++
			}
		}
		if len(errs) > 0 {
			report(k, blockApplied{State: "failed", Programs: progs,
				Detail: fmt.Sprintf("Firewall rule added for %d of %d programs. %s", added, len(progs), errs[0])})
			continue
		}
		report(k, blockApplied{State: "blocked", Programs: progs})
	}
	return next, out
}

func blockUniq(paths []string) []string {
	seen := map[string]bool{}
	var out []string
	for _, p := range paths {
		if p != "" && !seen[strings.ToLower(p)] {
			seen[strings.ToLower(p)] = true
			out = append(out, p)
		}
	}
	sort.Slice(out, func(i, j int) bool { return strings.ToLower(out[i]) < strings.ToLower(out[j]) })
	return out
}

// ─── state + the pass the job poll starts ────────────────────────────────────

func blockStatePath() string { return filepath.Join(filepath.Dir(statePath()), "ai-block.json") }

// blockLoad: a state file that cannot be read stops the pass: on Linux/macOS it holds the modes to put back, and
// starting over would record already-changed modes as the originals.
func blockLoad() (map[string]blockApplied, error) {
	m := map[string]blockApplied{}
	b, err := os.ReadFile(blockStatePath())
	if errors.Is(err, fs.ErrNotExist) {
		return m, nil
	}
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(b, &m); err != nil {
		return nil, fmt.Errorf("%s is damaged: %w", blockStatePath(), err)
	}
	return m, nil
}

// blockSave writes a new file and renames it over the old one, so a crash never leaves half a file.
func blockSave(m map[string]blockApplied) error {
	b, err := json.Marshal(m)
	if err != nil {
		return err
	}
	_ = os.MkdirAll(filepath.Dir(blockStatePath()), 0o700)
	tmp := blockStatePath() + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, blockStatePath())
}

var (
	blockMu     sync.Mutex
	blockLast   = "\x00" // the list of the last completed pass ("\x00": none yet, so the first poll always runs)
	blockLastAt time.Time
)

func blockSig(want []blockWant, unixOn bool) string {
	ks := make([]string, 0, len(want))
	for _, w := range want {
		ks = append(ks, w.Key)
	}
	sort.Strings(ks)
	return fmt.Sprintf("%t|%s", unixOn, strings.Join(ks, ","))
}

// blockRun applies the poll's list when it (or the Linux/Mac switch) changed, or every blockEvery while it is not empty.
func blockRun(apiToken string, want []blockWant, unixOn bool) {
	blockMu.Lock()
	defer blockMu.Unlock()
	sig := blockSig(want, unixOn)
	if sig == blockLast && (len(want) == 0 || time.Since(blockLastAt) < blockEvery) {
		return
	}
	applied, err := blockLoad()
	if err != nil {
		fmt.Fprintln(os.Stderr, "AI block: nothing changed:", err)
		return
	}
	if len(want) == 0 && len(applied) == 0 {
		blockLast, blockLastAt = sig, time.Now()
		return
	}
	var next map[string]blockApplied
	var results []blockResult
	if runtime.GOOS == "windows" {
		var b blocker = winBlocker{} // unblock only: no catalogue needed
		if len(want) > 0 {
			if wb, err := newWinBlocker(apiToken); err != nil {
				b = noBlocker{err: err}
			} else {
				b = wb
			}
		}
		next, results = blockReconcile(runtime.GOOS, want, applied, b)
	} else {
		var b unixBlocker = posixBlocker{} // unblock only: no catalogue needed
		if len(want) > 0 && unixOn {
			if pb, err := newPosixBlocker(apiToken); err != nil {
				b = posixBlocker{err: err}
			} else {
				b = pb
			}
		}
		next, results = blockReconcileUnix(want, applied, unixOn, b, blockSave)
	}
	if len(results) > 0 {
		_, code, err := post(base()+"/api/agents/ai-block-results", apiToken, map[string]any{"results": results})
		if err != nil || code != 200 {
			// keep the old state: the next poll redoes the (idempotent) pass and reports again
			fmt.Fprintf(os.Stderr, "AI block: results not sent (%d %v), retrying next poll\n", code, err)
			return
		}
		for _, r := range results {
			fmt.Printf("AI block %s: %s %s\n", r.Key, r.State, r.Detail)
		}
	}
	if err := blockSave(next); err != nil {
		fmt.Fprintln(os.Stderr, "AI block: state not saved:", err)
	}
	blockLast, blockLastAt = sig, time.Now()
}

// noBlocker: the programs cannot be found (no catalogue); rules can still be removed.
type noBlocker struct{ err error }

func (n noBlocker) find([]string) (map[string][]string, map[string][]int, error) {
	if n.err == nil {
		n.err = errors.New("not available on this system")
	}
	return nil, nil, n.err
}
func (noBlocker) kill(int) error               { return errors.New("not supported") }
func (noBlocker) ruleExists(name string) bool  { return winBlocker{}.ruleExists(name) }
func (noBlocker) addRule(string, string) error { return errors.New("not supported") }
func (noBlocker) delRule(name string) error    { return winBlocker{}.delRule(name) }

// ─── Windows: processes, install folders, netsh ──────────────────────────────

type winBlocker struct {
	idx   *aiIndex
	procs func() ([]collectors.AIProc, error)
}

func newWinBlocker(apiToken string) (winBlocker, error) {
	ctx, cancel := context.WithTimeout(context.Background(), aiSweepTimeout)
	defer cancel()
	cat := aiLoadCatalogue(ctx, apiToken)
	if !cat.On() {
		return winBlocker{}, errors.New("the AI catalogue is not available on this PC (AI discovery may be off)")
	}
	return winBlocker{idx: newAIIndex(cat, "windows", aiHomes("windows")),
		procs: blockProcs}, nil
}

// blockSafe: never this agent, never the operating system itself.
func blockSafe(exe string) bool {
	if runtime.GOOS != "windows" {
		return blockSafeUnix(exe)
	}
	if exe == "" || !strings.HasSuffix(strings.ToLower(exe), ".exe") {
		return false
	}
	if self, err := os.Executable(); err == nil && strings.EqualFold(filepath.Clean(self), filepath.Clean(exe)) {
		return false
	}
	sys := os.Getenv("SystemRoot")
	if sys == "" {
		sys = `C:\Windows`
	}
	return !strings.HasPrefix(strings.ToLower(filepath.Clean(exe)), strings.ToLower(filepath.Clean(sys))+`\`)
}

func (w winBlocker) find(keys []string) (map[string][]string, map[string][]int, error) {
	if w.idx == nil || w.procs == nil {
		return nil, nil, errors.New("no catalogue")
	}
	want := map[string]bool{}
	for _, k := range keys {
		want[k] = true
	}
	exes, pids := map[string][]string{}, map[string][]int{}
	ps, err := w.procs()
	if err != nil {
		return nil, nil, err
	}
	self := os.Getpid()
	for _, p := range ps {
		if p.PID <= 4 || p.PID == self {
			continue
		}
		for _, k := range w.idx.procKeys(p) {
			// an unreadable path (a protected process) is never stopped: blockSafe can't vouch for it
			if !want[k] || p.Path == "" || !blockSafe(p.Path) {
				continue
			}
			pids[k] = append(pids[k], p.PID)
			exes[k] = append(exes[k], p.Path)
		}
	}
	for _, o := range w.idx.installPaths {
		if !want[o.key] {
			continue
		}
		exes[o.key] = append(exes[o.key], blockInstallExes(o.Path, w.idx.byKey[o.key])...)
	}
	return exes, pids, nil
}

// blockInstallExes: .exe files under an install location whose name is one of the tool's process names (a generic
// name such as "server" never counts). An .exe location is searched from its folder. The catalogue's exact install
// FILE, when it is a program, is the tool itself even if its name is too short to count (LM Studio's Linux "lms").
func blockInstallExes(loc string, e *collectors.AIEntry) []string {
	if e == nil {
		return nil
	}
	names := blockToolNames(e)
	root := loc
	if strings.HasSuffix(strings.ToLower(loc), ".exe") {
		root = filepath.Dir(loc)
	}
	var out []string
	exact := blockExactProgram(loc)
	if exact {
		out = append(out, loc)
	}
	if len(names) == 0 {
		return out
	}
	seen := 0
	base := strings.Count(filepath.Clean(root), string(filepath.Separator))
	_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if seen++; seen > blockWalkMax {
			return filepath.SkipAll
		}
		if d.IsDir() {
			if strings.Count(filepath.Clean(p), string(filepath.Separator))-base >= blockWalkDepth {
				return filepath.SkipDir
			}
			return nil
		}
		if d.Type().IsRegular() && names[collectors.ProcName(d.Name())] && blockSafe(p) && !(exact && filepath.Clean(p) == filepath.Clean(loc)) {
			out = append(out, p)
		}
		return nil
	})
	return out
}

// blockExactProgram: the catalogue location is itself a program file (Windows: an .exe; Linux/macOS: runnable by
// someone) that blockSafe allows. A config or data file at a catalogue path is never a program.
func blockExactProgram(loc string) bool {
	fi, err := os.Stat(loc)
	if err != nil || !fi.Mode().IsRegular() || !blockSafe(loc) {
		return false
	}
	return runtime.GOOS == "windows" || fi.Mode()&0o111 != 0
}

func (winBlocker) kill(pid int) error {
	p, err := os.FindProcess(pid)
	if err != nil {
		return err
	}
	return p.Kill()
}

func netsh(args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), blockCmdTimeout)
	defer cancel()
	out, err := exec.CommandContext(ctx, "netsh", append([]string{"advfirewall", "firewall"}, args...)...).CombinedOutput()
	s := strings.TrimSpace(string(out))
	if err != nil {
		if s == "" {
			s = err.Error()
		}
		if len(s) > 200 {
			s = s[:200]
		}
		return s, errors.New(strings.Join(strings.Fields(s), " "))
	}
	return s, nil
}

func (winBlocker) ruleExists(name string) bool {
	_, err := netsh("show", "rule", "name="+name)
	return err == nil
}

func (winBlocker) addRule(name, exe string) error {
	_, err := netsh("add", "rule", "name="+name, "dir=out", "action=block", "program="+exe, "enable=yes", "profile=any",
		"description=CAIVA: AI tool rejected by your organization")
	return err
}

func (winBlocker) delRule(name string) error {
	_, err := netsh("delete", "rule", "name="+name)
	return err
}
