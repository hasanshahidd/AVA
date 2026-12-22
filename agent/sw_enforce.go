// Software enforcement on any installed program (agent 1.5.4), not only AI tools.
//
// The server sends this PC's own recorded item (the "target": name, publisher, install folders, Linux packages, as
// this PC reported them in its software list), signed. Before acting the agent re-reads its software list: the item
// must still be there as recorded, else "changed" and nothing is done. It then acts only on:
//   - processes whose program file is inside one of those exact install folders (or, Linux, belongs to that package);
//   - program files inside those folders (keep stopped: no network, denied the right to run / chmod -x).
//
// Never on a name alone, never a system folder, this agent or a security tool (blockSafe, actionProtected, swLocWhy).
//
// "sw_block" is the standing keep-stopped list for non-AI software: the same reconcile as the AI block (ai_block.go:
// stop, firewall rule, deny running; re-applied every 5 minutes; undone exactly when the item leaves the list), with
// its own state file sw-block.json and results to /api/agents/sw-block-results. Each entry is signed:
//
//	caiva-sw-block-v1|<sha256 hex of this agent's token>|<asset id>|<key>|<sha256 hex of target>
package main

import (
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
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"avaagent/collectors"
)

const (
	swMaxDepth   = 4
	swMaxVisited = 4000
	swMaxFiles   = 200
	swChanged    = "This PC's software list no longer shows it as recorded (removed, moved or updated). Nothing was done."
)

type swTarget struct {
	Type      string   `json:"type"`
	Name      string   `json:"name"`
	Publisher string   `json:"publisher"`
	OS        string   `json:"os"`
	Locations []string `json:"locations"`
	Packages  []string `json:"packages"`
	Versions  []string `json:"versions"`
	// sent while this PC still has the agentless login's keep-stopped changes for the item (it moved to the agent):
	// Windows the files denied the right to run, Linux/macOS "path:octal mode before"; see swInherit
	Inherit []string `json:"inherit,omitempty"`
	// uninstall: the exact command the admin saw in the check; the PC runs its own only when it is the same
	Expect string `json:"expect,omitempty"`
}

func swParse(target string) (swTarget, error) {
	var t swTarget
	if err := json.Unmarshal([]byte(target), &t); err != nil {
		return t, err
	}
	if t.Type != "software" || strings.TrimSpace(t.Name) == "" {
		return t, errors.New("not a software target")
	}
	return t, nil
}

var swSpaces = regexp.MustCompile(`\s+`)

func swNorm(s string) string {
	return strings.ToLower(strings.TrimSpace(swSpaces.ReplaceAllString(s, " ")))
}

// swSamePath: Windows paths ignore case; a trailing separator never matters.
func swSamePath(a, b string) bool {
	a, b = strings.TrimRight(filepath.Clean(a), `\/`), strings.TrimRight(filepath.Clean(b), `\/`)
	if runtime.GOOS == "windows" {
		return strings.EqualFold(a, b)
	}
	return a == b
}

// swInLoc: the file is inside the folder (or is the folder's own .app bundle program on macOS).
func swInLoc(path, loc string) bool {
	p, l := filepath.Clean(path), strings.TrimRight(filepath.Clean(loc), `\/`)
	if runtime.GOOS == "windows" {
		p, l = strings.ToLower(p), strings.ToLower(l)
	}
	return strings.HasPrefix(p, l+string(filepath.Separator))
}

// swStillThere: this PC's software list still has the item exactly as the server recorded it: every recorded folder
// and every recorded package (one still matching must not carry the others along).
func swStillThere(t swTarget, list []sw) bool {
	if len(t.Locations)+len(t.Packages) == 0 {
		return false
	}
	has := func(ok func(e sw) bool) bool {
		for _, e := range list {
			if swNorm(e.Name) == swNorm(t.Name) && swNorm(e.Publisher) == swNorm(t.Publisher) && ok(e) {
				return true
			}
		}
		return false
	}
	for _, l := range t.Locations {
		if !has(func(e sw) bool { return e.InstallLocation != "" && swSamePath(e.InstallLocation, l) }) {
			return false
		}
	}
	for _, p := range t.Packages {
		if !has(func(e sw) bool { return e.Scope == "package" && e.Name == p }) {
			return false
		}
	}
	return true
}

// swTooWide: folders that hold many programs, never an install folder of one.
var swTooWide = map[string]bool{"/": true, "/usr": true, "/usr/local": true, "/usr/bin": true, "/usr/local/bin": true,
	"/usr/share": true, "/usr/lib": true, "/usr/local/share": true, "/usr/local/lib": true, "/opt": true,
	"/applications": true, "/home": true, "/users": true, "/root": true, "/mnt": true, "/media": true, "/srv": true,
	"/var": true, "/tmp": true, "/library": true, "/snap": true, "/etc": true, "/boot": true}

// swUserDirs: per-user folders that hold many programs (C:\Users\x\AppData\Local, ...\Programs, Documents ...).
var swUserDirs = map[string]bool{"appdata": true, "local": true, "roaming": true, "locallow": true, "programs": true,
	"documents": true, "desktop": true, "downloads": true, "temp": true, "onedrive": true}

// swLocWhy: "" when CAIVA may act inside this folder, else why not.
func swLocWhy(loc string) string {
	if strings.HasPrefix(loc, `\\`) || strings.HasPrefix(loc, "//") {
		return "its recorded install folder is a network or device path" // UNC, \\?\ and \\.\ never pass
	}
	if !filepath.IsAbs(loc) {
		return "its recorded install folder is not a full path"
	}
	c := filepath.Clean(loc)
	if runtime.GOOS == "windows" {
		low := strings.ToLower(c)
		parts := strings.Split(strings.TrimRight(low, `\`), `\`)
		if len(parts) < 3 || !blockSafe(filepath.Join(c, "x.exe")) {
			return "its recorded install folder is a system or shared folder"
		}
		last := parts[len(parts)-1]
		if last == "program files" || last == "program files (x86)" || last == "common files" || last == "programdata" ||
			(parts[1] == "users" && (len(parts) == 3 || swUserDirs[last])) {
			return "its recorded install folder is a shared folder"
		}
	} else {
		low := strings.ToLower(c)
		parts := strings.Split(strings.Trim(low, "/"), "/")
		if swTooWide[low] || !blockSafeUnix(filepath.Join(c, "x")) ||
			(len(parts) == 2 && (parts[0] == "home" || parts[0] == "users")) {
			return "its recorded install folder is a system or shared folder"
		}
	}
	if self, err := os.Executable(); err == nil && swInLoc(self, c) {
		return "the CAIVA agent itself is in that folder"
	}
	// a link (Windows junction) at the folder or any folder above it could lead into a system folder
	if real, err := filepath.EvalSymlinks(c); err == nil && !strings.EqualFold(filepath.Clean(real), c) {
		return "its recorded install folder is a link"
	}
	return ""
}

var swUninstaller = regexp.MustCompile(`(?i)^(unins\w*|uninstall\w*)\.exe$`)

// swDirFiles: the program files inside an install folder (Windows: .exe; Linux/macOS: regular files with a run
// permission, no links), at most swMaxDepth deep and swMaxFiles files. Uninstallers are left alone (keep stopped must
// not stop an uninstall).
func swDirFiles(dir string) []string {
	var out []string
	visited := 0
	root := filepath.Clean(dir)
	_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		visited++
		if err != nil || visited > swMaxVisited || len(out) >= swMaxFiles {
			if d != nil && d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		if d.IsDir() {
			if rel, _ := filepath.Rel(root, p); rel != "." && strings.Count(rel, string(filepath.Separator)) >= swMaxDepth-1 {
				return filepath.SkipDir
			}
			return nil
		}
		if d.Type()&fs.ModeSymlink != 0 || !d.Type().IsRegular() {
			return nil
		}
		if runtime.GOOS == "windows" {
			if strings.HasSuffix(strings.ToLower(p), ".exe") && !swUninstaller.MatchString(d.Name()) && blockSafe(p) &&
				!actionProtected(p) {
				out = append(out, p)
			}
			return nil
		}
		if fi, err := d.Info(); err == nil && fi.Mode()&blockExecBits != 0 && blockSafeUnix(p) && !actionProtected(p) {
			out = append(out, p)
		}
		return nil
	})
	sort.Strings(out)
	return out
}

// swPackageFiles: a Linux package's program files (dpkg, else rpm): regular files with a run permission.
func swPackageFiles(pkg string) ([]string, error) {
	if !regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9.+_:-]*$`).MatchString(pkg) {
		return nil, errors.New("not a package name")
	}
	out := run("dpkg", "-L", pkg)
	if strings.TrimSpace(out) == "" {
		out = run("rpm", "-ql", pkg)
	}
	var files []string
	for _, line := range strings.Split(out, "\n") {
		p := strings.TrimSpace(line)
		if !strings.HasPrefix(p, "/") {
			continue
		}
		if strings.Contains(p, "/systemd/system/") || strings.HasPrefix(p, "/etc/init.d/") {
			// shortcut: a package that runs a system service is refused here; stopping services is phase 2 (systemd)
			return nil, errors.New("it runs a system service (not stopped in this version)")
		}
		if fi, err := os.Lstat(p); err == nil && fi.Mode().IsRegular() && fi.Mode()&blockExecBits != 0 {
			files = append(files, p)
		}
	}
	if len(files) == 0 {
		return nil, errors.New("no program files found for the package")
	}
	return files, nil
}

// swSoftwareOnce: the software list read at most once per poll's actions (reading it takes a few seconds).
func swSoftwareOnce() func() []sw {
	var once sync.Once
	var list []sw
	return func() []sw {
		once.Do(func() { list = software() })
		return list
	}
}

// swResolve: the processes and program files of this PC's recorded item (see the file comment).
func swResolve(t swTarget, env *actionEnv, ps []collectors.AIProc) (match []collectors.AIProc, files []string, unsure int,
	state, detail string) {
	if env.software == nil {
		return nil, nil, 0, "failed", "Could not read this PC's software list."
	}
	list := env.software()
	if len(list) == 0 {
		return nil, nil, 0, "failed", "Could not read this PC's software list."
	}
	if !swStillThere(t, list) {
		return nil, nil, 0, "changed", swChanged
	}
	for _, l := range t.Locations {
		if why := swLocWhy(l); why != "" {
			return nil, nil, 0, "refused", "Not done: " + why + "."
		}
		files = append(files, env.dirFiles(l)...)
	}
	pkg := map[string]bool{}
	for _, p := range t.Packages {
		if runtime.GOOS != "linux" || env.pkgFiles == nil {
			continue
		}
		pf, err := env.pkgFiles(p)
		if err != nil {
			return nil, nil, 0, "failed", "Could not read the package " + strconv.Quote(p) + ": " + err.Error()
		}
		for _, f := range pf {
			pkg[f] = true
		}
	}
	self := os.Getpid()
	for _, p := range ps {
		if p.PID <= 4 || p.PID == self || p.Path == "" || !blockSafe(p.Path) || actionProtected(p.Path) {
			continue
		}
		in := pkg[p.Path]
		for _, l := range t.Locations {
			in = in || swInLoc(p.Path, l)
		}
		if in {
			match = append(match, p)
		}
	}
	return match, blockUniq(files), 0, "", ""
}

// ─── the standing keep-stopped list ("sw_block") ─────────────────────────────

type swWant struct {
	Key     string `json:"key"`
	Name    string `json:"name"`
	Mode    string `json:"mode"`
	Target  string `json:"target"`
	AssetID int    `json:"asset_id"`
	Sig     string `json:"sig"`
}

func swBlockMessage(w swWant, tokenHash string) []byte {
	sum := sha256.Sum256([]byte(w.Target))
	return []byte(strings.Join([]string{"caiva-sw-block-v1", tokenHash, strconv.Itoa(w.AssetID), w.Key,
		hex.EncodeToString(sum[:])}, "|"))
}

// swVerifyAll: every entry checks out with the kept key and reads as a target; any that does not stops the pass (an
// entry dropped here would otherwise be "allowed again" and its block undone).
func swVerifyAll(want []swWant, pub ed25519.PublicKey, tokenHash string) (map[string]swTarget, error) {
	if len(want) > 0 && len(pub) != ed25519.PublicKeySize {
		return nil, errors.New("no signing key from the server yet")
	}
	out := map[string]swTarget{}
	for _, w := range want {
		sig, err := base64.StdEncoding.DecodeString(w.Sig)
		if err != nil || !ed25519.Verify(pub, swBlockMessage(w, tokenHash), sig) {
			return nil, fmt.Errorf("%s: the signature does not check out", w.Key)
		}
		t, err := swParse(w.Target)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", w.Key, err)
		}
		out[w.Key] = t
	}
	return out, nil
}

// swFind: for each kept-stopped key, its processes (pids, and their program files) and the program files inside its
// recorded folders. Entries whose folder may not be acted on, or that left this PC's software list, find nothing.
func swFind(ts map[string]swTarget, keys []string, ps []collectors.AIProc, list []sw, dirFiles func(string) []string) (
	map[string][]string, map[string][]int) {
	exes, pids := map[string][]string{}, map[string][]int{}
	env := &actionEnv{software: func() []sw { return list }, dirFiles: dirFiles}
	for _, k := range keys {
		t, ok := ts[k]
		if !ok {
			continue
		}
		t.Packages = nil // keep stopped acts on own install folders only (system packages: a later step)
		match, files, _, state, _ := swResolve(t, env, ps)
		if state != "" {
			continue
		}
		for _, p := range match {
			pids[k] = append(pids[k], p.PID)
			exes[k] = append(exes[k], p.Path)
		}
		exes[k] = blockUniq(append(exes[k], files...))
	}
	return exes, pids
}

// swWinBlocker: the AI block's Windows blocker, finding programs by the signed targets instead of the catalogue.
type swWinBlocker struct {
	winBlocker
	ts   map[string]swTarget
	list []sw
}

func (b swWinBlocker) find(keys []string) (map[string][]string, map[string][]int, error) {
	ps, err := blockProcs()
	if err != nil {
		return nil, nil, err
	}
	exes, pids := swFind(b.ts, keys, ps, b.list, swDirFiles)
	return exes, pids, nil
}

func (b swWinBlocker) own(key, exe string) bool {
	t, ok := b.ts[key]
	if !ok || !blockSafe(exe) || actionProtected(exe) {
		return false
	}
	for _, l := range t.Locations {
		if swLocWhy(l) == "" && swInLoc(exe, l) {
			return true
		}
	}
	return false
}

// swInherit: a PC that moved from the agentless login to the agent takes over what that login changed (one method
// per PC). Recorded as this agent's own, so allow again undoes it exactly, and its first-seen mode wins over the
// agent's own reading (the run bit is already off). Only files inside the item's own folders are taken; a file the
// agent already recorded keeps its record. Returns how many were taken.
func swInherit(goos string, applied map[string]blockApplied, ts map[string]swTarget) int {
	n := 0
	for k, t := range ts {
		a, took := applied[k], 0
		for _, e := range t.Inherit {
			path, mode, ok := swInheritEntry(goos, e)
			if !ok || !swInherits(t, path) {
				continue
			}
			if goos == "windows" {
				if blockHas(a.Denied, path) {
					continue
				}
				a.Denied = append(a.Denied, path)
			} else {
				if _, had := a.Modes[path]; had {
					continue
				}
				if a.Modes == nil {
					a.Modes = map[string]uint32{}
				}
				a.Modes[path] = mode
			}
			took++ // not added to Programs: the next pass then differs and reports, so the server sees the agent own it
		}
		if took > 0 {
			if a.State == "" {
				a.State = "blocked"
			}
			applied[k] = a
			n += took
		}
	}
	return n
}

// swInheritEntry: Windows a path; elsewhere "path:mode" with the mode in octal as the script read it (stat %a),
// turned into the agent's own form (fs.FileMode bits), and the path must be its own real path (no link).
func swInheritEntry(goos, e string) (string, uint32, bool) {
	if goos == "windows" {
		return e, 0, e != ""
	}
	i := strings.LastIndex(e, ":")
	if i <= 0 {
		return "", 0, false
	}
	m, err := strconv.ParseUint(e[i+1:], 8, 32)
	if err != nil || m > 0o7777 {
		return "", 0, false
	}
	path := e[:i]
	if real, err := filepath.EvalSymlinks(path); err != nil || real != path {
		return "", 0, false
	}
	mode := fs.FileMode(m & 0o777)
	if m&0o4000 != 0 {
		mode |= fs.ModeSetuid
	}
	if m&0o2000 != 0 {
		mode |= fs.ModeSetgid
	}
	if m&0o1000 != 0 {
		mode |= fs.ModeSticky
	}
	return path, uint32(mode), true
}

func swInherits(t swTarget, path string) bool {
	if !blockSafe(path) || actionProtected(path) {
		return false
	}
	for _, l := range t.Locations {
		if swLocWhy(l) == "" && swInLoc(path, l) {
			return true
		}
	}
	return false
}

func swBlockStatePath() string { return filepath.Join(filepath.Dir(statePath()), "sw-block.json") }

var (
	swBlockMu     sync.Mutex
	swBlockLast   = "\x00"
	swBlockLastAt time.Time
)

// swBlockRun applies the poll's "sw_block" when it changed, or every blockEvery while it is not empty.
func swBlockRun(apiToken string, want []swWant, serverKey string) {
	swBlockMu.Lock()
	defer swBlockMu.Unlock()
	bw := make([]blockWant, 0, len(want))
	for _, w := range want {
		bw = append(bw, blockWant{Key: w.Key, Name: w.Name, Mode: blockDenyRun})
	}
	sig := blockSig(bw, true)
	if sig == swBlockLast && (len(want) == 0 || time.Since(swBlockLastAt) < blockEvery) {
		return
	}
	applied, err := blockLoadFrom(swBlockStatePath())
	if err != nil {
		fmt.Fprintln(os.Stderr, "Software block: nothing changed:", err)
		return
	}
	if len(want) == 0 && len(applied) == 0 {
		swBlockLast, swBlockLastAt = sig, time.Now()
		return
	}
	pub, _ := actionKey(serverKey)
	sum := sha256.Sum256([]byte(apiToken))
	ts, err := swVerifyAll(want, pub, hex.EncodeToString(sum[:]))
	if err != nil {
		fmt.Fprintln(os.Stderr, "Software block: nothing changed:", err)
		return
	}
	swInherit(runtime.GOOS, applied, ts)
	var list []sw
	if len(want) > 0 {
		list = software()
	}
	var next map[string]blockApplied
	var results []blockResult
	switch {
	case runtime.GOOS == "windows" && len(want) > 0 && !agentPrivileged():
		next, results = blockNeedsAdmin(bw, applied)
	case runtime.GOOS == "windows":
		next, results = blockReconcile(runtime.GOOS, bw, applied, swWinBlocker{ts: ts, list: list})
	default:
		save := func(m map[string]blockApplied) error { return blockSaveTo(swBlockStatePath(), m) }
		next, results = blockReconcileUnix(bw, applied, true, newSwUnixBlocker(ts, list), save)
	}
	if len(results) > 0 {
		_, code, err := post(base()+"/api/agents/sw-block-results", apiToken, map[string]any{"results": results})
		if err != nil || code != 200 {
			fmt.Fprintf(os.Stderr, "Software block: results not sent (%d %v), retrying next poll\n", code, err)
			return
		}
		for _, r := range results {
			fmt.Printf("Software block %s: %s %s\n", r.Key, r.State, r.Detail)
		}
	}
	if err := blockSaveTo(swBlockStatePath(), next); err != nil {
		fmt.Fprintln(os.Stderr, "Software block: state not saved:", err)
	}
	swBlockLast, swBlockLastAt = sig, time.Now()
}
