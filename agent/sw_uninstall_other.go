//go:build !windows

package main

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"syscall"
	"time"
)

var swPkgName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9.+_:-]*$`)

// swSystemDirs: a package with files here is part of the system (dpkg "essential" covers only a few; rpm has none).
var swSystemDirs = []string{"/bin/", "/sbin/", "/usr/sbin/", "/lib/", "/lib32/", "/lib64/", "/boot/", "/usr/lib/systemd/"}

// swPkgGuard: why a package is never uninstalled (system files, a security tool or the CAIVA agent), else "".
func swPkgGuard(p, tool string) string {
	list := "-L"
	if tool == "rpm" {
		list = "-ql"
	}
	out, _ := swOut(map[string]string{"dpkg": "dpkg", "rpm": "rpm"}[tool], list, p)
	for _, f := range strings.Split(out, "\n") {
		f = strings.TrimSpace(f)
		for _, d := range swSystemDirs {
			if strings.HasPrefix(f, d) {
				return "Not done: " + strconvQuote(p) + " installs system files (" + f + "), so it is not uninstalled."
			}
		}
		if strings.HasPrefix(f, "/") && actionProtected(f) {
			return swUninstallGuardedWhy(filepath.Base(f))
		}
	}
	return ""
}

// swUninstallFindOS (Linux): the item's own packages, removed with dpkg -r / rpm -e: exactly those packages, never the
// packages that need them (dpkg and rpm refuse then, and say so) and never "essential" ones.
func swUninstallFindOS(t swTarget) (swUninstall, string, string) {
	if runtime.GOOS != "linux" {
		return swUninstall{}, "not_supported", "Uninstall on a Mac is not in this version. Keep it stopped instead."
	}
	if len(t.Packages) == 0 {
		return swUninstall{}, "not_supported", "It is not from a package on this PC (installed from a file or a script), " +
			"so there is no clean uninstall. Keep it stopped instead."
	}
	for _, p := range t.Packages {
		if !swPkgName.MatchString(p) {
			return swUninstall{}, "refused", "Not done: " + strconvQuote(p) + " is not a package name."
		}
	}
	if n := swUninstallGuarded(t.Locations); n != "" {
		return swUninstall{}, "refused", swUninstallGuardedWhy(n)
	}
	if _, err := exec.LookPath("dpkg-query"); err == nil && swDpkgAll(t.Packages, true) {
		for _, p := range t.Packages {
			if out, _ := swOut("dpkg-query", "-W", "-f=${Essential}", p); strings.TrimSpace(out) == "yes" {
				return swUninstall{}, "refused", "Not done: " + strconvQuote(p) + " is an essential system package."
			}
			if why := swPkgGuard(p, "dpkg"); why != "" {
				return swUninstall{}, "refused", why
			}
		}
		return swUninstall{exe: "dpkg", args: append([]string{"-r"}, t.Packages...), entry: "dpkg", pkgs: t.Packages,
			Command: "dpkg -r " + strings.Join(t.Packages, " ")}, "", ""
	}
	if _, err := exec.LookPath("rpm"); err == nil && swRpmAll(t.Packages, true) {
		for _, p := range t.Packages {
			if why := swPkgGuard(p, "rpm"); why != "" {
				return swUninstall{}, "refused", why
			}
		}
		return swUninstall{exe: "rpm", args: append([]string{"-e"}, t.Packages...), entry: "rpm", pkgs: t.Packages,
			Command: "rpm -e " + strings.Join(t.Packages, " ")}, "", ""
	}
	return swUninstall{}, "changed", "Its package (" + strings.Join(t.Packages, ", ") + ") is not installed on this PC " +
		"any more, so nothing was run."
}

func swOut(name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, name, args...).Output()
	return string(out), err
}

// swDpkgAll: every package is installed (want true) / none is (want false).
func swDpkgAll(pkgs []string, want bool) bool {
	for _, p := range pkgs {
		out, _ := swOut("dpkg-query", "-W", "-f=${Status}", p)
		if strings.Contains(out, "install ok installed") != want {
			return false
		}
	}
	return true
}

func swRpmAll(pkgs []string, want bool) bool {
	for _, p := range pkgs {
		if _, err := swOut("rpm", "-q", p); (err == nil) != want {
			return false
		}
	}
	return true
}

func swUninstallRunOS(u swUninstall, timeout time.Duration) (int, string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, u.exe, u.args...)
	cmd.Env = append(os.Environ(), "DEBIAN_FRONTEND=noninteractive", "LC_ALL=C")
	// on timeout: ask dpkg / rpm to stop (a KILL mid-transaction can break the package database), kill after 30 s
	cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGTERM) }
	cmd.WaitDelay = 30 * time.Second
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	err := cmd.Run()
	if ctx.Err() != nil {
		return -1, out.String(), errUninstallTimeout
	}
	return swExitCode(err), out.String(), err
}

func swUninstallGoneOS(u swUninstall) bool {
	if u.entry == "rpm" {
		return swRpmAll(u.pkgs, false)
	}
	return swDpkgAll(u.pkgs, false)
}
