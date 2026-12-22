//go:build windows

package main

import (
	"bytes"
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

// Where the machine-wide uninstall entries are (tests point these at HKCU).
var (
	swUninstRoot  = registry.LOCAL_MACHINE
	swUninstBase  = `SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall`
	swUninstUsers = true // also look for a per-user install (HKEY_USERS), to say why it is not uninstalled
)

var (
	swGUID = regexp.MustCompile(`^\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}$`)
	swInno = regexp.MustCompile(`(?i)^unins\d{3}\.exe$`)
	// an NSIS uninstaller is named as one (uninst.exe, Uninstall X.exe); any program may embed the NSIS name
	swUninstName = regexp.MustCompile(`(?i)^unins`)
	swUnlocked   = "Its uninstaller, or a folder above it, can be changed by people who are not administrators, so CAIVA " +
		"does not run it with system rights. Uninstall it by hand."
	swNoKnownSilent = "Its uninstaller has no silent switch CAIVA knows (Windows Installer, a quiet uninstall entry, " +
		"Inno Setup or NSIS), and a hidden window would wait forever. Uninstall it by hand, or keep it stopped."
)

type swUninstEntry struct {
	key, name, publisher, loc, quiet, uninst string
	msi                                      bool
	view                                     uint32
}

func swUninstRead(root registry.Key, path string, view uint32) (swUninstEntry, bool) {
	k, err := registry.OpenKey(root, path, registry.QUERY_VALUE|view)
	if err != nil {
		return swUninstEntry{}, false
	}
	defer k.Close()
	get := func(n string) string {
		v, typ, _ := k.GetStringValue(n)
		if typ == registry.EXPAND_SZ { // as PowerShell reads it (agentless): %ProgramFiles%\... expanded
			if x, err := registry.ExpandString(v); err == nil {
				v = x
			}
		}
		return strings.TrimSpace(v)
	}
	msi, _, _ := k.GetIntegerValue("WindowsInstaller")
	return swUninstEntry{key: path, name: get("DisplayName"), publisher: get("Publisher"),
		loc: strings.Trim(get("InstallLocation"), `"`), quiet: get("QuietUninstallString"), uninst: get("UninstallString"),
		msi: msi == 1, view: view}, true
}

// swUninstEntries: the uninstall entries under root\base that are this item (name, publisher, recorded folder).
func swUninstEntries(root registry.Key, base string, t swTarget, views []uint32) []swUninstEntry {
	var hits []swUninstEntry
	seen := map[string]bool{}
	for _, view := range views {
		k, err := registry.OpenKey(root, base, registry.ENUMERATE_SUB_KEYS|view)
		if err != nil {
			continue
		}
		names, _ := k.ReadSubKeyNames(-1)
		k.Close()
		for _, n := range names {
			e, ok := swUninstRead(root, base+`\`+n, view)
			if !ok || swNorm(e.name) != swNorm(t.Name) || swNorm(e.publisher) != swNorm(t.Publisher) || e.loc == "" {
				continue
			}
			in := false
			for _, l := range t.Locations {
				in = in || swSamePath(e.loc, l)
			}
			id := strings.ToLower(n + "|" + e.loc + "|" + e.uninst)
			if in && !seen[id] {
				seen[id] = true
				hits = append(hits, e)
			}
		}
	}
	return hits
}

func swUninstPerUser(t swTarget) bool {
	k, err := registry.OpenKey(registry.USERS, "", registry.ENUMERATE_SUB_KEYS)
	if err != nil {
		return false
	}
	sids, _ := k.ReadSubKeyNames(-1)
	k.Close()
	for _, sid := range sids {
		if len(swUninstEntries(registry.USERS, sid+`\Software\Microsoft\Windows\CurrentVersion\Uninstall`, t,
			[]uint32{0})) > 0 {
			return true
		}
	}
	return false
}

func swUninstallFindOS(t swTarget) (swUninstall, string, string) {
	if len(t.Locations) == 0 {
		return swUninstall{}, "not_supported", "No install folder is recorded for it on this PC, so CAIVA cannot tell " +
			"its uninstall entry exactly."
	}
	for _, l := range t.Locations {
		if why := swLocWhy(l); why != "" {
			return swUninstall{}, "refused", "Not done: " + why + "."
		}
	}
	hits := swUninstEntries(swUninstRoot, swUninstBase, t, []uint32{registry.WOW64_64KEY, registry.WOW64_32KEY})
	switch {
	case len(hits) == 0 && swUninstUsers && swUninstPerUser(t):
		return swUninstall{}, "not_supported", "It is installed for one user only (in their profile). Uninstalling it as " +
			"that user is not in this version: uninstall it in their session, or keep it stopped."
	case len(hits) == 0:
		return swUninstall{}, "changed", "Its uninstall entry is not on this PC as recorded (name, publisher and install " +
			"folder), so nothing was run."
	case len(hits) > 1:
		return swUninstall{}, "refused", "More than one uninstall entry matches it, so CAIVA does not choose. Uninstall it by hand."
	}
	e := hits[0]
	u := swUninstall{entry: e.key, view: e.view}
	if n := swUninstallGuarded(t.Locations); n != "" {
		return u, "refused", swUninstallGuardedWhy(n)
	}
	base := filepath.Base(e.key)
	switch {
	case e.msi && swGUID.MatchString(base):
		sys := os.Getenv("SystemRoot")
		if sys == "" {
			sys = `C:\Windows`
		}
		u.exe = filepath.Join(sys, "System32", "msiexec.exe")
		u.Command = `"` + u.exe + `" /x ` + strings.ToUpper(base) + " /qn /norestart"
		return u, "", ""
	case e.quiet != "":
		exe, args := swParseCmd(e.quiet)
		if !swUninstOwn(t, exe) {
			return u, "not_supported", "Its quiet uninstall command does not run a program inside its own install folder."
		}
		if !swUninstLockedOK(exe) {
			return u, "not_supported", swUnlocked
		}
		u.exe, u.Command = exe, strings.TrimSpace(`"`+exe+`" `+args)
		return u, "", ""
	}
	exe, args := swParseCmd(e.uninst)
	if !swUninstOwn(t, exe) {
		if e.uninst == "" {
			return u, "not_supported", "Its uninstall entry has no uninstall command."
		}
		return u, "not_supported", "Its uninstall command does not run a program inside its own install folder."
	}
	if !swUninstLockedOK(exe) {
		return u, "not_supported", swUnlocked
	}
	silent := ""
	switch {
	case swInno.MatchString(filepath.Base(exe)) && swExists(strings.TrimSuffix(exe, filepath.Ext(exe))+".dat"):
		silent = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
	case swUninstName.MatchString(filepath.Base(exe)) && swFileHas(exe, []byte("Nullsoft")):
		silent = "/S"
	default:
		return u, "not_supported", swNoKnownSilent
	}
	u.exe, u.Command = exe, strings.TrimSpace(`"`+exe+`" `+strings.TrimSpace(args+" "+silent))
	return u, "", ""
}

// swParseCmd splits an uninstall command line into the program and the rest: "C:\x\a.exe" /y, or C:\x\a.exe /y.
func swParseCmd(s string) (exe, args string) {
	s = strings.TrimSpace(s)
	if strings.HasPrefix(s, `"`) {
		if i := strings.Index(s[1:], `"`); i >= 0 {
			return s[1 : i+1], strings.TrimSpace(s[i+2:])
		}
		return "", ""
	}
	if i := strings.Index(strings.ToLower(s), ".exe"); i >= 0 {
		return s[:i+4], strings.TrimSpace(s[i+4:])
	}
	return "", ""
}

// swUninstOwn: the uninstaller is a plain program file inside one of the item's own (allowed) folders.
func swUninstOwn(t swTarget, exe string) bool {
	if exe == "" || !filepath.IsAbs(exe) || strings.HasPrefix(exe, `\\`) || filepath.Clean(exe) != exe ||
		!blockSafe(exe) || actionProtected(exe) {
		return false
	}
	fi, err := os.Lstat(exe)
	if err != nil || !fi.Mode().IsRegular() {
		return false
	}
	if real, err := filepath.EvalSymlinks(exe); err != nil || !strings.EqualFold(real, exe) { // a junction above it
		return false
	}
	for _, l := range t.Locations {
		if swLocWhy(l) == "" && swInLoc(exe, l) {
			return true
		}
	}
	return false
}

func swExists(p string) bool { _, err := os.Stat(p); return err == nil }

// swFileHas: the file (its first 4 MiB) contains b.
func swFileHas(p string, b []byte) bool {
	f, err := os.Open(p)
	if err != nil {
		return false
	}
	defer f.Close()
	buf := make([]byte, 4<<20)
	n, _ := f.Read(buf)
	return bytes.Contains(buf[:n], b)
}

func swUninstallRunOS(u swUninstall, timeout time.Duration) (int, string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, u.exe)
	cmd.SysProcAttr = &syscall.SysProcAttr{CmdLine: u.Command, HideWindow: true}
	// shortcut: a program the uninstaller started may outlive it (no job object); WaitDelay stops waiting for its output
	cmd.WaitDelay = 10 * time.Second
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	err := cmd.Run()
	if ctx.Err() != nil {
		return -1, out.String(), errUninstallTimeout
	}
	return swExitCode(err), out.String(), err
}

func swUninstallGoneOS(u swUninstall) bool {
	k, err := registry.OpenKey(swUninstRoot, u.entry, registry.QUERY_VALUE|u.view)
	if err == nil {
		k.Close()
		return false
	}
	return errors.Is(err, registry.ErrNotExist)
}

// The people who may change the uninstaller: only they are trusted to choose what runs with system rights.
var swTrustedSIDs = map[string]bool{
	"S-1-5-18":     true, // SYSTEM
	"S-1-5-32-544": true, // Administrators
	"S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464": true, // TrustedInstaller
}

const (
	swFileAddFile    = 0x2  // FILE_WRITE_DATA / FILE_ADD_FILE (a planted DLL beside the uninstaller)
	swFileAppend     = 0x4  // FILE_APPEND_DATA / FILE_ADD_SUBDIRECTORY
	swFileDeleteKids = 0x40 // FILE_DELETE_CHILD
	swInheritOnly    = 0x8  // INHERIT_ONLY_ACE: applies to the children only
)

// swUninstLocked: no one but SYSTEM, Administrators and TrustedInstaller can change the uninstaller, add a file
// beside it, or delete, rename or re-permission a folder above it (up to the drive root), and they own the file and
// its folder.
func swUninstLocked(exe string) bool {
	risky := uint32(swFileAddFile | swFileAppend | windows.DELETE | windows.WRITE_DAC | windows.WRITE_OWNER |
		windows.GENERIC_WRITE | windows.GENERIC_ALL)
	dir := filepath.Dir(exe)
	if !swAdminOnly(exe, risky, true) || !swAdminOnly(dir, risky|swFileDeleteKids, true) {
		return false
	}
	above := uint32(windows.DELETE | swFileDeleteKids | windows.WRITE_DAC | windows.WRITE_OWNER | windows.GENERIC_ALL)
	for p := filepath.Dir(dir); p != dir; dir, p = p, filepath.Dir(p) {
		if !swAdminOnly(p, above, false) {
			return false
		}
	}
	return true
}

// swAdminOnly: no allow entry for anyone else grants any of the risky rights (an entry it cannot read: no).
func swAdminOnly(path string, risky uint32, ownerToo bool) bool {
	sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT,
		windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		return false
	}
	if ownerToo {
		if o, _, err := sd.Owner(); err != nil || o == nil || !swTrusted(o) {
			return false
		}
	}
	dacl, _, err := sd.DACL()
	if err != nil || dacl == nil { // no DACL: everyone may do anything
		return false
	}
	for i := uint32(0); i < uint32(dacl.AceCount); i++ {
		var ace *windows.ACCESS_ALLOWED_ACE
		if windows.GetAce(dacl, i, &ace) != nil {
			return false
		}
		switch ace.Header.AceType {
		case windows.ACCESS_DENIED_ACE_TYPE:
			continue
		case windows.ACCESS_ALLOWED_ACE_TYPE:
		default:
			return false // object / callback entries: not read here, so not trusted
		}
		if ace.Header.AceFlags&swInheritOnly != 0 || uint32(ace.Mask)&risky == 0 {
			continue
		}
		if !swTrusted((*windows.SID)(unsafe.Pointer(&ace.SidStart))) {
			return false
		}
	}
	return true
}

var swUninstLockedOK = swUninstLocked // tests in a temp folder (owned by the user running them) replace it

func swTrusted(sid *windows.SID) bool { return swTrustedSIDs[sid.String()] }
