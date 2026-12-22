// Blocking a rejected AI tool on Linux and macOS (agent 1.5.1). See ai_block.go for the poll and the state file.
//
// Neither system can block one program's outgoing traffic with its built-in firewall, and blocking the vendor's
// addresses for the whole machine would also cut approved tools. So, only while the server says the tenant's
// "Also block on Linux and Mac" switch is on:
//  1. its program files lose their execute permission. Each file's mode before the block is saved in ai-block.json
//     BEFORE it is changed, and unblock (the tool approved again, or the switch turned off) puts that exact mode back;
//  2. then its running processes are stopped (TERM, then KILL after 5 s), so a service manager cannot restart it.
//
// Nothing is deleted, uninstalled or rewritten. Only programs that run from the tool's catalogue install folder, or
// from a folder named after the tool, are acted on: a program that merely shares its name (/usr/local/bin/goose is
// also a database tool) is left alone and reported. Files are only those named like the tool's catalogue process
// names (never python, node...), outside the system folders (blockSafeUnix), not linked to another file.
// Re-checked every 5 minutes while blocked: a relaunch is stopped and an update that restored the permission is undone.
package main

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"

	"avaagent/collectors"
)

const (
	blockUnixOff   = "Blocking on Linux and Mac is turned off in AI discovery settings. This computer reports the tool but does not block it."
	blockExecBits  = fs.FileMode(0o111)
	blockModeBits  = fs.ModePerm | fs.ModeSetuid | fs.ModeSetgid | fs.ModeSticky
	blockNeedsRoot = "needs root: the CAIVA agent must run as root to stop the tool and change its program files"
	blockUnsure    = "Running here, but not from the tool's own folder, so it was left alone (another program may share its name)."
)

// blockNeverUnix: folders whose files are never stopped or changed (the operating system itself).
var blockNeverUnix = []string{"/bin/", "/sbin/", "/usr/sbin/", "/lib/", "/lib32/", "/lib64/", "/usr/lib/systemd/",
	"/usr/libexec/", "/System/", "/boot/", "/etc/", "/proc/", "/sys/", "/dev/"}

// blockNeverNames: shared runtimes and system tools whose file never loses its run permission, whatever a catalogue
// entry says (a tool running under them is still stopped).
var blockNeverNames = map[string]bool{"python": true, "python3": true, "node": true, "java": true, "deno": true,
	"bun": true, "electron": true, "ruby": true, "perl": true, "sh": true, "bash": true, "zsh": true, "sudo": true,
	"systemd": true, "launchd": true, "nvidia-smi": true, "docker": true, "containerd": true}

// unixFound: what blocking a tool would act on. unsure: processes that only share the tool's name (left alone).
type unixFound struct {
	exes   map[string][]string
	pids   map[string][]int
	unsure map[string]int
}

// unixBlocker is everything that touches the computer (tests use a fake).
type unixBlocker interface {
	find(keys []string) (unixFound, error)
	stop(pids []int)
	mode(path string) (fs.FileMode, error) // a regular, unlinked file's permission bits
	chmod(path string, m fs.FileMode) error
}

// blockSafeUnix: an absolute path, not this agent, not in a system folder (checked on the real file too).
func blockSafeUnix(exe string) bool {
	if !strings.HasPrefix(exe, "/") {
		return false
	}
	paths := []string{path.Clean(exe)}
	if real, err := filepath.EvalSymlinks(exe); err == nil {
		paths = append(paths, real)
	}
	self, _ := os.Executable()
	selfReal, _ := filepath.EvalSymlinks(self)
	for _, p := range paths {
		if (self != "" && p == filepath.Clean(self)) || (selfReal != "" && p == selfReal) {
			return false
		}
		for _, d := range blockNeverUnix {
			if strings.HasPrefix(p, d) {
				return false
			}
		}
	}
	return true
}

// blockRestore puts every saved mode back; a file that is gone needs nothing. Returns the ones that failed.
func blockRestore(b unixBlocker, modes map[string]uint32) (map[string]uint32, error) {
	left := map[string]uint32{}
	var first error
	for _, p := range blockSortedKeys(modes) {
		if err := b.chmod(p, fs.FileMode(modes[p])); err != nil && !errors.Is(err, fs.ErrNotExist) {
			left[p] = modes[p]
			if first == nil {
				first = fmt.Errorf("%s: %w", blockBase(p), err)
			}
		}
	}
	return left, first
}

func blockSortedKeys(m map[string]uint32) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// blockUniqExact: Linux and macOS paths are case-sensitive (blockUniq folds case for Windows).
func blockUniqExact(paths []string) []string {
	seen := map[string]bool{}
	var out []string
	for _, p := range paths {
		if p != "" && !seen[p] {
			seen[p] = true
			out = append(out, p)
		}
	}
	sort.Strings(out)
	return out
}

// blockReconcileUnix brings a Linux or macOS computer to the wanted list. on: the server's Linux/Mac switch.
// save persists the state; it is called before any file is changed, so the original modes are never lost.
func blockReconcileUnix(want []blockWant, applied map[string]blockApplied, on bool, b unixBlocker,
	save func(map[string]blockApplied) error) (map[string]blockApplied, []blockResult) {
	next := map[string]blockApplied{}
	for k, v := range applied {
		next[k] = v
	}
	var out []blockResult
	report := func(key string, a blockApplied) {
		prev, had := applied[key]
		next[key] = a
		if !had || prev.State != a.State || !blockSame(prev.Programs, a.Programs) || (a.State != "blocked" && prev.Detail != a.Detail) {
			out = append(out, blockResult{Key: key, State: a.State, Detail: a.Detail, Programs: blockNames(a.Programs)})
		}
	}
	wanted := map[string]bool{}
	var keys []string
	for _, w := range want {
		if w.Key != "" && !wanted[w.Key] {
			wanted[w.Key] = true
			keys = append(keys, w.Key)
		}
	}
	sort.Strings(keys)

	// 1. unblock what is no longer wanted, and everything when the switch is off
	old := make([]string, 0, len(applied))
	for k := range applied {
		old = append(old, k)
	}
	sort.Strings(old)
	for _, k := range old {
		a := applied[k]
		if on && wanted[k] {
			continue
		}
		if len(a.Modes) == 0 {
			delete(next, k) // nothing was changed here
			continue
		}
		left, err := blockRestore(b, a.Modes)
		if err != nil {
			report(k, blockApplied{State: "failed", Detail: "Could not put the program's permission back. " + err.Error(),
				Programs: blockSortedKeys(left), Modes: left})
			continue
		}
		delete(next, k)
		out = append(out, blockResult{Key: k, State: "unblocked"})
	}
	if len(keys) == 0 {
		return next, out
	}
	if !on {
		for _, k := range keys {
			if _, failed := next[k]; !failed {
				report(k, blockApplied{State: "not_supported", Detail: blockUnixOff})
			}
		}
		return next, out
	}

	// 2. block what is wanted: save each new original mode, remove the run permission, then stop the processes
	found, err := b.find(keys)
	if err != nil {
		for _, k := range keys {
			a := applied[k]
			st := "failed"
			if err.Error() == blockNeedsRoot {
				st = "needs_admin" // 1.5.4: the fix is to run the agent as root, not a failure of the tool
			}
			report(k, blockApplied{State: st, Detail: "Could not block here: " + err.Error(), Programs: a.Programs, Modes: a.Modes})
		}
		return next, out
	}
	owner := map[string]string{} // a file is held by one tool's block only, so two blocks never restore it twice
	for k, a := range next {
		for p := range a.Modes {
			owner[p] = k
		}
	}
	var stopping []int
	for _, k := range keys {
		prev, had := applied[k]
		modes := map[string]uint32{}
		for p, m := range prev.Modes {
			modes[p] = m
		}
		now := map[string]fs.FileMode{}
		progs := blockUniqExact(found.exes[k])
		var errs []string
		fresh := false
		for _, p := range progs {
			if o, held := owner[p]; held && o != k {
				continue
			}
			m, err := b.mode(p)
			if errors.Is(err, fs.ErrNotExist) {
				continue // replaced or removed while it runs: stopping the process is enough
			}
			if err != nil {
				errs = append(errs, blockBase(p)+": "+err.Error())
				continue
			}
			now[p] = m
			if _, saved := modes[p]; !saved {
				modes[p], fresh = uint32(m), true
				owner[p] = k
			}
		}
		if fresh {
			staged := prev
			staged.Modes = modes
			next[k] = staged
			if err := save(next); err != nil {
				if had {
					next[k] = prev
				} else {
					delete(next, k)
				}
				report(k, blockApplied{State: "failed", Detail: "Nothing changed: the block could not be saved first. " + err.Error(),
					Programs: prev.Programs, Modes: prev.Modes})
				continue
			}
		}
		for _, p := range blockSortedFileModes(now) {
			if m := now[p]; m&blockExecBits != 0 {
				if err := b.chmod(p, m&^blockExecBits); err != nil {
					errs = append(errs, blockBase(p)+": "+err.Error())
				}
			}
		}
		stopping = append(stopping, found.pids[k]...)
		if len(modes) == 0 {
			detail := blockNotFound
			if found.unsure[k] > 0 {
				detail = blockUnsure
			}
			report(k, blockApplied{State: "not_found", Detail: detail})
			continue
		}
		a := blockApplied{State: "blocked", Programs: blockSortedKeys(modes), Modes: modes}
		if len(errs) > 0 {
			a.State = "failed"
			a.Detail = fmt.Sprintf("Could not stop %d of %d programs from starting. %s", len(errs), len(progs), errs[0])
		}
		report(k, a)
	}
	b.stop(stopping) // one wait for every tool: at most 5 s per pass
	return next, out
}

func blockSortedFileModes(m map[string]fs.FileMode) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// blockToolNames: the tool's own process names, never a generic one (python, node, java...).
func blockToolNames(e *collectors.AIEntry) map[string]bool {
	names := map[string]bool{}
	if e == nil {
		return names
	}
	for _, p := range e.Procs {
		if n := collectors.ProcName(p); n != "" && !aiGenericName(n) && !blockNeverNames[n] {
			names[n] = true
		}
	}
	return names
}

// blockOwnFolder: the program runs from the tool's catalogue install folder, or a folder named after the tool.
func blockOwnFolder(idx *aiIndex, key, exe string) bool {
	norm := aiNormPath(exe)
	for _, loc := range idx.locs[key] {
		if strings.HasPrefix(norm, loc+"/") {
			return true
		}
	}
	return idx.pathNames(norm, key)
}

// blockFindUnix: the wanted tools' running processes (to stop) and program files (to make non-executable).
// A process is matched as the AI sweep matches it, and then only acted on when it runs from the tool's own folder.
// Its file is only changed when it is named like the tool (a tool running under python3 is stopped, python3 itself
// is never touched). PID 1, kernel threads (no path), this agent and anything in a system folder are left alone.
func blockFindUnix(idx *aiIndex, keys []string, ps []collectors.AIProc, self int) unixFound {
	want := map[string]bool{}
	for _, k := range keys {
		want[k] = true
	}
	f := unixFound{exes: map[string][]string{}, pids: map[string][]int{}, unsure: map[string]int{}}
	for _, p := range ps {
		if p.PID <= 1 || p.PID == self || p.Path == "" || !blockSafeUnix(p.Path) {
			continue
		}
		for _, k := range idx.procKeys(p) {
			if !want[k] {
				continue
			}
			if !blockOwnFolder(idx, k, p.Path) {
				f.unsure[k]++
				continue
			}
			f.pids[k] = append(f.pids[k], p.PID)
			if blockToolNames(idx.byKey[k])[collectors.ProcName(p.Path)] {
				f.exes[k] = append(f.exes[k], p.Path)
			}
		}
	}
	for _, o := range idx.installPaths {
		if want[o.key] {
			f.exes[o.key] = append(f.exes[o.key], blockInstallExes(o.Path, idx.byKey[o.key])...)
		}
	}
	return f
}
