package main

// Uninstall (one-time, behind the organization's uninstall switch on the server, and only after a check on the PC
// showed the admin the exact command). The PC finds its own uninstall command again from its own records (Windows:
// the one machine-wide uninstall entry with the item's name, publisher and recorded install folder; Linux: the item's
// own packages) and runs it only when it is exactly the command the admin saw ("expect" in the signed target). Then it
// checks: the entry or package is gone, nothing of it still runs and no program file is left in its folders.
// Never: a per-user install (it must run as that user), an uninstaller with no known silent switch (a hidden window
// would hang), a program outside its own folder, a Mac (not in this version).

import (
	"errors"
	"fmt"
	"io/fs"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"avaagent/collectors"
)

const (
	swUninstallTimeout = 10 * time.Minute
	swUninstallTail    = 500
)

// swUninstall: what this PC would run to uninstall an item.
type swUninstall struct {
	Command string   // exactly what runs, as the admin saw it in the check
	exe     string   // the program run
	args    []string // Linux: its arguments (Windows runs Command as the raw command line)
	entry   string   // Windows: the uninstall entry's key; Linux: "dpkg" / "rpm"
	view    uint32   // Windows: the registry view of the entry
	pkgs    []string // Linux: the packages
}

var (
	swUninstallFind   = swUninstallFindOS // (t) -> the command, or a state and why not
	swUninstallRun    = swUninstallRunOS  // runs it: exit code, output, error (not an exit code)
	swUninstallGone   = swUninstallGoneOS // the entry / packages are no longer there
	swUninstallWait   = 5 * time.Second   // between checks after it ran
	swUninstallSettle = 2 * time.Minute   // some uninstallers hand over to a copy of themselves and return at once
)

// swUninstallPreview: the command for the check (preview), or why there is none.
func swUninstallPreview(t swTarget) (cmd, why string) {
	u, st, detail := swUninstallFind(t)
	if st != "" {
		return "", detail
	}
	return u.Command, ""
}

func swUninstallDo(a aiAction, env *actionEnv, r actionResult) actionResult {
	t, err := swParse(a.Target)
	if err != nil {
		r.State, r.Detail = "failed", "The target sent by the server cannot be read: "+err.Error()
		return r
	}
	ps, err := env.procs()
	if err != nil {
		r.State, r.Detail = "failed", "Could not list the running programs: "+err.Error()
		return r
	}
	match, _, _, state, detail := swResolve(t, env, ps)
	if state != "" {
		r.State, r.Detail = state, detail
		return r
	}
	u, st, why := swUninstallFind(t)
	if st != "" {
		r.State, r.Detail = st, why
		return r
	}
	r.Uninstall = u.Command
	if t.Expect == "" || u.Command != t.Expect {
		r.State = "changed"
		r.Detail = "Not run: the uninstall command on this PC is now " + strconvQuote(u.Command) +
			", not the one that was checked. Check on the PC again."
		return r
	}
	r.Programs = actionNames(match)
	if len(match) > 0 {
		pids := make([]int, 0, len(match))
		for _, p := range match {
			pids = append(pids, p.PID)
		}
		env.stop(pids)
		r.Stopped = len(pids)
		r.Notice = env.notify(a.Name)
	}
	code, out, runErr := swUninstallRun(u, swUninstallTimeout)
	if errors.Is(runErr, errUninstallTimeout) {
		r.State, r.Detail = "failed", "The uninstaller did not finish in 10 minutes and was ended."
		return r
	}
	if runErr != nil && code < 0 {
		r.State, r.Detail = "failed", "The uninstaller could not run: "+runErr.Error()
		return r
	}
	r.ExitCode = &code
	gone, procs, files := swUninstallCheck(t, u, env, match)
	tail := swTail(out)
	switch {
	case gone && procs == 0 && files == 0:
		r.State, r.Detail = "done", fmt.Sprintf("Uninstalled (exit code %d).", code)
		if code == 3010 {
			r.Detail += " Windows asks for a restart to finish."
		}
		return r
	case gone:
		r.State = "partly"
		r.Detail = fmt.Sprintf("Uninstalled (exit code %d), but %d program file(s) are left in its folder and %d of its "+
			"programs still run.", code, files, procs)
		return r
	default:
		r.State, r.Detail = "failed", fmt.Sprintf("The uninstaller ended with exit code %d, but it is still installed.", code)
	}
	if tail != "" {
		r.Detail += " Output: " + tail
	}
	return r
}

var errUninstallTimeout = errors.New("timed out")

// swUninstallCheck waits (up to swUninstallSettle) until the entry is gone, nothing of it runs and no program file
// is left in its folders; returns what it found last.
func swUninstallCheck(t swTarget, u swUninstall, env *actionEnv, before []collectors.AIProc) (gone bool, procs, files int) {
	until := time.Now().Add(swUninstallSettle)
	for {
		gone = swUninstallGone(u)
		procs, files = 0, 0
		if ps, err := env.procs(); err == nil {
			was := map[int]bool{}
			for _, p := range before {
				was[p.PID] = true
			}
			for _, p := range ps {
				in := was[p.PID]
				for _, l := range t.Locations {
					in = in || swInLoc(p.Path, l)
				}
				if in {
					procs++
				}
			}
		}
		for _, l := range t.Locations {
			files += len(env.dirFiles(l))
		}
		if (gone && procs == 0 && files == 0) || !time.Now().Before(until) {
			return gone, procs, files
		}
		time.Sleep(swUninstallWait)
	}
}

func swTail(out string) string {
	out = strings.Join(strings.Fields(out), " ")
	if len(out) > swUninstallTail {
		out = "…" + out[len(out)-swUninstallTail:]
	}
	return out
}

func strconvQuote(s string) string { return "\"" + s + "\"" }

// swExitCode: the exit code of a finished command, -1 when it did not run.
func swExitCode(err error) int {
	if err == nil {
		return 0
	}
	var ee *exec.ExitError
	if errors.As(err, &ee) {
		return ee.ExitCode()
	}
	return -1
}

// swUninstallGuarded: the name of a security tool or of the CAIVA agent among these files and folders (folders at
// most swMaxDepth deep, swMaxVisited entries, links not followed), else "". Such software is never uninstalled.
func swUninstallGuarded(paths []string) string {
	found := ""
	for _, root := range paths {
		visited := 0
		root = filepath.Clean(root)
		_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
			visited++
			if found != "" || visited > swMaxVisited {
				return filepath.SkipAll
			}
			if err != nil {
				return nil
			}
			if d.IsDir() {
				if rel, _ := filepath.Rel(root, p); rel != "." && strings.Count(rel, string(filepath.Separator)) >= swMaxDepth-1 {
					return filepath.SkipDir
				}
				return nil
			}
			if actionProtected(p) {
				found = d.Name()
			}
			return nil
		})
		if found != "" {
			return found
		}
	}
	return ""
}

func swUninstallGuardedWhy(name string) string {
	return "Not done: its files include " + strconvQuote(name) + ", a security tool or the CAIVA agent, which CAIVA never removes."
}
