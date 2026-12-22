//go:build windows

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/windows/registry"
)

func goosName() string { return runtime.GOOS }

func TestSoftwareUninstallParsesCommands(t *testing.T) {
	for in, want := range map[string][2]string{
		`"C:\Program Files\X\unins000.exe"`:          {`C:\Program Files\X\unins000.exe`, ""},
		`"C:\Program Files\X\uninst.exe" /a "b c"`:   {`C:\Program Files\X\uninst.exe`, `/a "b c"`},
		`C:\Program Files\X\Uninstall X.exe --force`: {`C:\Program Files\X\Uninstall X.exe`, "--force"},
		`MsiExec.exe /X{1}`:                          {"MsiExec.exe", "/X{1}"},
		`rundll32 foo`:                               {"", ""},
	} {
		if e, a := swParseCmd(in); e != want[0] || a != want[1] {
			t.Errorf("%s -> %q %q", in, e, a)
		}
	}
}

// swUninstTestKey: a test uninstall list under HKCU (never the PC's real one), removed after the test.
func swUninstTestKey(t *testing.T) string {
	oroot, obase, ousers, olocked := swUninstRoot, swUninstBase, swUninstUsers, swUninstLockedOK
	base := `SOFTWARE\CAIVA-agent-test\Uninstall`
	swUninstRoot, swUninstBase, swUninstUsers = registry.CURRENT_USER, base, false
	swUninstLockedOK = func(string) bool { return true } // temp folders belong to the user running the test
	t.Cleanup(func() {
		swUninstRoot, swUninstBase, swUninstUsers, swUninstLockedOK = oroot, obase, ousers, olocked
		_ = swRegDeleteTree(registry.CURRENT_USER, `SOFTWARE\CAIVA-agent-test`)
	})
	return base
}

func TestSoftwareUninstallRunsOnlyWhatOnlyAdminsCanChange(t *testing.T) {
	sys := os.Getenv("SystemRoot")
	if !swUninstLocked(filepath.Join(sys, "System32", "notepad.exe")) {
		t.Fatal("a system program (TrustedInstaller / Administrators only) must count as locked")
	}
	exe := filepath.Join(t.TempDir(), "unins000.exe") // the user's own folder: they can change it
	_ = os.WriteFile(exe, []byte("MZ"), 0o755)
	if swUninstLocked(exe) {
		t.Fatal("a program the user can change must never run with system rights")
	}
}

func swRegDeleteTree(root registry.Key, path string) error {
	k, err := registry.OpenKey(root, path, registry.ENUMERATE_SUB_KEYS)
	if err == nil {
		subs, _ := k.ReadSubKeyNames(-1)
		k.Close()
		for _, s := range subs {
			_ = swRegDeleteTree(root, path+`\`+s)
		}
	}
	return registry.DeleteKey(root, path)
}

func swUninstTestEntry(t *testing.T, base, name string, vals map[string]string, msi bool) {
	k, _, err := registry.CreateKey(registry.CURRENT_USER, base+`\`+name, registry.SET_VALUE)
	if err != nil {
		t.Fatal(err)
	}
	defer k.Close()
	for n, v := range vals {
		_ = k.SetStringValue(n, v)
	}
	if msi {
		_ = k.SetDWordValue("WindowsInstaller", 1)
	}
}

func TestSoftwareUninstallFindsTheExactSilentCommand(t *testing.T) {
	base := swUninstTestKey(t)
	dir := filepath.Join(t.TempDir(), "Lab App")
	_ = os.MkdirAll(dir, 0o755)
	tgt := swTarget{Name: "Lab App", Publisher: "Lab", Locations: []string{dir}}
	entry := map[string]string{"DisplayName": "Lab App", "Publisher": "Lab", "InstallLocation": dir}

	// Windows Installer: msiexec with the product code, built here (never the entry's own text)
	swUninstTestEntry(t, base, "{12345678-1234-1234-1234-123456789ABC}", map[string]string{"DisplayName": "Lab App",
		"Publisher": "Lab", "InstallLocation": dir + `\`, "UninstallString": `cmd /c whatever`}, true)
	u, st, why := swUninstallFindOS(tgt)
	if st != "" || !strings.HasSuffix(u.Command, `\System32\msiexec.exe" /x {12345678-1234-1234-1234-123456789ABC} /qn /norestart`) {
		t.Fatalf("%q %s %s", u.Command, st, why)
	}
	_ = swRegDeleteTree(registry.CURRENT_USER, base+`\{12345678-1234-1234-1234-123456789ABC}`)

	// a setup program: Inno (unins000.exe + .dat), NSIS (its file says Nullsoft), unknown -> not offered
	inno := filepath.Join(dir, "unins000.exe")
	_ = os.WriteFile(inno, []byte("MZ"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "unins000.dat"), []byte("x"), 0o644)
	swUninstTestEntry(t, base, "Lab App_is1", map[string]string{"DisplayName": "Lab App", "Publisher": "Lab",
		"InstallLocation": dir, "UninstallString": `"` + inno + `"`}, false)
	if u, st, _ := swUninstallFindOS(tgt); st != "" || u.Command != `"`+inno+`" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART` {
		t.Fatalf("inno: %q %s", u.Command, st)
	}
	nsis := filepath.Join(dir, "uninstall.exe")
	_ = os.WriteFile(nsis, []byte("MZ....Nullsoft Install System"), 0o755)
	swUninstTestEntry(t, base, "Lab App_is1", map[string]string{"UninstallString": `"` + nsis + `"`}, false)
	if u, st, _ := swUninstallFindOS(tgt); st != "" || u.Command != `"`+nsis+`" /S` {
		t.Fatalf("nsis: %q %s", u.Command, st)
	}
	// a folder a normal user can change: never run with system rights
	swUninstLockedOK = swUninstLocked
	if _, st, why := swUninstallFindOS(tgt); st != "not_supported" || why != swUnlocked {
		t.Fatalf("user-writable uninstaller: %s %s", st, why)
	}
	swUninstLockedOK = func(string) bool { return true }
	_ = os.WriteFile(nsis, []byte("MZ unknown"), 0o755)
	if _, st, why := swUninstallFindOS(tgt); st != "not_supported" || why != swNoKnownSilent {
		t.Fatalf("unknown: %s %s", st, why)
	}
	// a quiet command wins, but only for a program inside the item's own folder
	swUninstTestEntry(t, base, "Lab App_is1", map[string]string{"QuietUninstallString": `"` + nsis + `" /quiet`}, false)
	if u, st, _ := swUninstallFindOS(tgt); st != "" || u.Command != `"`+nsis+`" /quiet` {
		t.Fatalf("quiet: %q %s", u.Command, st)
	}
	swUninstTestEntry(t, base, "Lab App_is1", map[string]string{"QuietUninstallString": `"C:\Windows\System32\cmd.exe" /c del x`}, false)
	if _, st, _ := swUninstallFindOS(tgt); st != "not_supported" {
		t.Fatalf("a program outside its folder must never run: %s", st)
	}
	// a security tool in its folder: never uninstalled
	_ = os.WriteFile(filepath.Join(dir, "MsMpEng.exe"), []byte("MZ"), 0o755)
	if _, st, why := swUninstallFindOS(tgt); st != "refused" || !strings.Contains(why, "MsMpEng.exe") {
		t.Fatalf("security tool: %s %s", st, why)
	}
	_ = os.Remove(filepath.Join(dir, "MsMpEng.exe"))
	// not as recorded (another folder), or two entries -> nothing
	if _, st, _ := swUninstallFindOS(swTarget{Name: "Lab App", Publisher: "Lab", Locations: []string{dir + "2"}}); st != "changed" {
		t.Fatal(st)
	}
	swUninstTestEntry(t, base, "Lab App copy", entry, false)
	if _, st, _ := swUninstallFindOS(tgt); st != "refused" {
		t.Fatalf("two entries: %s", st)
	}
}

// TestSoftwareUninstallLiveWindows installs a test program of its own (a sleeping program plus an Inno-style
// uninstaller built here, registered in a test list under HKCU), checks it, uninstalls it for real and checks that
// everything is gone. Run it only on purpose: set CAIVA_ACTION_LIVE=1.
func TestSoftwareUninstallLiveWindows(t *testing.T) {
	if os.Getenv("CAIVA_ACTION_LIVE") != "1" {
		t.Skip("set CAIVA_ACTION_LIVE=1 to install and uninstall a test program on this PC")
	}
	base := swUninstTestKey(t)
	dir := filepath.Join(t.TempDir(), "CAIVA Uninstall Test")
	_ = os.MkdirAll(dir, 0o755)
	gobuild := func(out, src string) {
		f := filepath.Join(t.TempDir(), "main.go")
		_ = os.WriteFile(f, []byte(src), 0o644)
		c := exec.Command(filepath.Join(runtime.GOROOT(), "bin", "go"), "build", "-o", out, f)
		c.Env = append(os.Environ(), "GOTOOLCHAIN=local", "GO111MODULE=off")
		if b, err := c.CombinedOutput(); err != nil {
			t.Fatalf("build: %v %s", err, b)
		}
	}
	app := filepath.Join(dir, "caiva-uninstall-test.exe")
	gobuild(app, "package main\n\nimport \"time\"\n\nfunc main() { time.Sleep(10 * time.Minute) }\n")
	// the uninstaller: needs the silent switch, removes the app and its entry, then itself (as Inno does, after exit)
	uninst := filepath.Join(dir, "unins000.exe")
	gobuild(uninst, `package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

func main() {
	if !strings.Contains(strings.Join(os.Args, " "), "/VERYSILENT") {
		os.Exit(5)
	}
	self, _ := os.Executable()
	dir := filepath.Dir(self)
	_ = os.Remove(filepath.Join(dir, "caiva-uninstall-test.exe"))
	_ = exec.Command("reg", "delete", os.Getenv("CAIVA_TEST_KEY"), "/f").Run()
	c := exec.Command("cmd")
	c.SysProcAttr = &syscall.SysProcAttr{CmdLine: "cmd /c ping -n 3 127.0.0.1 >nul & del /q \"" + self + "\" \"" +
		filepath.Join(dir, "unins000.dat") + "\""}
	_ = c.Start()
}
`)
	_ = os.WriteFile(filepath.Join(dir, "unins000.dat"), []byte("x"), 0o644)
	t.Setenv("CAIVA_TEST_KEY", `HKCU\`+base+`\CAIVA Uninstall Test_is1`)
	swUninstTestEntry(t, base, "CAIVA Uninstall Test_is1", map[string]string{"DisplayName": "CAIVA Uninstall Test",
		"Publisher": "CAIVA Lab", "InstallLocation": dir, "UninstallString": `"` + uninst + `"`}, false)
	proc := exec.Command(app)
	if err := proc.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = proc.Process.Kill() })
	time.Sleep(time.Second)

	tgt := swTarget{Type: "software", Name: "CAIVA Uninstall Test", Publisher: "CAIVA Lab", Locations: []string{dir}}
	env := &actionEnv{now: time.Now(), privileged: true, procs: blockProcs, stop: actionStop,
		notify: func(string) bool { return false }, dirFiles: swDirFiles,
		software: func() []sw { return []sw{{Name: tgt.Name, Publisher: tgt.Publisher, InstallLocation: dir}} }}
	cmd, why := swUninstallPreview(tgt)
	want := `"` + uninst + `" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART`
	if cmd != want {
		t.Fatalf("check: %q %s", cmd, why)
	}
	osettle := swUninstallSettle
	swUninstallSettle = 30 * time.Second
	defer func() { swUninstallSettle = osettle }()
	tgt.Expect = cmd
	tj, _ := jsonText(tgt)
	r := swUninstallDo(aiAction{ID: 1, Kind: "uninstall", Type: "software", Name: tgt.Name, Target: tj}, env, actionResult{})
	t.Logf("uninstall: %+v", r)
	if r.State != "done" || r.Stopped != 1 {
		t.Fatalf("%+v", r)
	}
	for i := 0; i < 20 && swExists(uninst); i++ { // like Inno, the uninstaller removes itself just after it ends
		time.Sleep(500 * time.Millisecond)
	}
	if swExists(app) || swExists(uninst) {
		t.Fatal("program files left")
	}
	if k, err := registry.OpenKey(registry.CURRENT_USER, base+`\CAIVA Uninstall Test_is1`, registry.QUERY_VALUE); err == nil {
		k.Close()
		t.Fatal("entry left")
	}
}
