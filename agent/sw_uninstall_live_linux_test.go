//go:build linux

package main

import (
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"
)

// TestSoftwareUninstallLiveLinux installs the lab's own test package (CAIVA_TEST_DEB, a .deb made for this test),
// checks it, uninstalls it for real with dpkg -r and checks it is gone. Run it only on purpose, as root, on a lab
// machine: CAIVA_ACTION_LIVE=1 CAIVA_TEST_DEB=/path/caiva-lab-pkg.deb.
func TestSoftwareUninstallLiveLinux(t *testing.T) {
	deb := os.Getenv("CAIVA_TEST_DEB")
	if os.Getenv("CAIVA_ACTION_LIVE") != "1" || deb == "" {
		t.Skip("lab only: CAIVA_ACTION_LIVE=1 CAIVA_TEST_DEB=<test .deb>")
	}
	const pkg = "caiva-lab-pkg"
	if out, err := exec.Command("dpkg", "-i", deb).CombinedOutput(); err != nil {
		t.Fatalf("install the test package: %v %s", err, out)
	}
	var e sw
	for _, s := range software() {
		if s.Scope == "package" && s.Name == pkg {
			e = s
		}
	}
	if e.Name == "" {
		t.Fatal("the test package is not in the software list")
	}
	tgt := swTarget{Type: "software", Name: e.Name, Publisher: e.Publisher, Packages: []string{pkg}}
	cmd, why := swUninstallPreview(tgt)
	if cmd != "dpkg -r "+pkg {
		t.Fatalf("check: %q %s", cmd, why)
	}
	tgt.Expect = cmd
	tj, _ := jsonText(tgt)
	env := &actionEnv{now: time.Now(), privileged: true, procs: blockProcs, stop: actionStop,
		notify: func(string) bool { return false }, dirFiles: swDirFiles, pkgFiles: swPackageFiles,
		software: swSoftwareOnce()}
	r := swUninstallDo(aiAction{ID: 1, Kind: "uninstall", Type: "software", Name: e.Name, Target: tj}, env, actionResult{})
	t.Logf("uninstall: %+v", r)
	if r.State != "done" {
		t.Fatalf("%+v", r)
	}
	if out, _ := exec.Command("dpkg-query", "-W", "-f=${Status}", pkg).Output(); strings.Contains(string(out), "install ok installed") {
		t.Fatal("still installed")
	}
	// a package with system files is never offered (lab: iproute2 ships /bin/ip)
	if u, st, why := swUninstallFindOS(swTarget{Type: "software", Packages: []string{"iproute2"}}); st != "refused" ||
		!strings.Contains(why, "system files") {
		t.Fatalf("iproute2: %q %s %s", u.Command, st, why)
	}
	// an essential package is never offered
	if u, st, why := swUninstallFindOS(swTarget{Type: "software", Packages: []string{"bash"}}); st != "refused" {
		t.Fatalf("bash: %q %s %s", u.Command, st, why)
	}
}
