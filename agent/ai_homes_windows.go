//go:build windows

package main

import (
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

// keysIrregularOK: Go marks a OneDrive (cloud) file as irregular even when it is on the disk; keysCloudOnly decides.
const keysIrregularOK = fs.ModeIrregular

// keysCloudOnly: a file or folder whose data is not on this PC (OneDrive Files On-Demand and the like): reading it
// would download it, so the sweep leaves it alone.
func keysCloudOnly(d fs.DirEntry) bool {
	const offline, recallOnOpen, recallOnDataAccess = 0x1000, 0x40000, 0x400000
	info, err := d.Info()
	if err != nil {
		return true
	}
	a, ok := info.Sys().(*syscall.Win32FileAttributeData)
	return ok && a.FileAttributes&(offline|recallOnOpen|recallOnDataAccess) != 0
}

// keysFixedDrives: the root of every fixed (local disk) drive, e.g. C:\ and D:\.
func keysFixedDrives() []string {
	mask, err := windows.GetLogicalDrives()
	if err != nil {
		return nil
	}
	var out []string
	for i := 0; i < 26; i++ {
		if mask&(1<<uint(i)) == 0 {
			continue
		}
		root := string(rune('A'+i)) + `:\`
		if p, err := windows.UTF16PtrFromString(root); err == nil && windows.GetDriveType(p) == windows.DRIVE_FIXED {
			out = append(out, root)
		}
	}
	return out
}

// aiWinProfiles: every profile folder Windows lists (ProfileList), so a profile on another drive or a moved
// Users folder is read too. The service accounts' profiles (under the Windows folder) are left out.
func aiWinProfiles() []string {
	k, err := registry.OpenKey(registry.LOCAL_MACHINE, `SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList`,
		registry.ENUMERATE_SUB_KEYS|registry.READ)
	if err != nil {
		return nil
	}
	defer k.Close()
	sids, err := k.ReadSubKeyNames(-1)
	if err != nil {
		return nil
	}
	sysRoot := strings.ToLower(os.Getenv("SystemRoot"))
	var out []string
	for _, sid := range sids {
		sk, err := registry.OpenKey(k, sid, registry.QUERY_VALUE)
		if err != nil {
			continue
		}
		p, _, err := sk.GetStringValue("ProfileImagePath")
		sk.Close()
		if err != nil || p == "" {
			continue
		}
		if x, err := registry.ExpandString(p); err == nil {
			p = x
		}
		if sysRoot != "" && strings.HasPrefix(strings.ToLower(p), sysRoot) {
			continue
		}
		out = append(out, p)
	}
	return out
}

// keysWinEnv: the machine environment (HKLM Session Manager) and the user environment of every loaded profile hive
// (HKEY_USERS\<sid>\Environment; user = its profile folder name, service accounts left out). Raw (unexpanded) strings.
func keysWinEnv() []keyEnv {
	out := keysRegEnv(registry.LOCAL_MACHINE, `SYSTEM\CurrentControlSet\Control\Session Manager\Environment`, "machine", "")
	sids, err := registry.USERS.ReadSubKeyNames(-1)
	if err != nil {
		return out
	}
	sysRoot := strings.ToLower(os.Getenv("SystemRoot"))
	for _, sid := range sids {
		pk, err := registry.OpenKey(registry.LOCAL_MACHINE, `SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\`+sid, registry.QUERY_VALUE)
		if err != nil {
			continue
		}
		p, _, err := pk.GetStringValue("ProfileImagePath")
		pk.Close()
		if x, e := registry.ExpandString(p); e == nil {
			p = x
		}
		if err != nil || p == "" || (sysRoot != "" && strings.HasPrefix(strings.ToLower(p), sysRoot)) {
			continue
		}
		out = append(out, keysRegEnv(registry.USERS, sid+`\Environment`, "user", filepath.Base(p))...)
	}
	return out
}

func keysRegEnv(root registry.Key, path, scope, user string) []keyEnv {
	k, err := registry.OpenKey(root, path, registry.QUERY_VALUE)
	if err != nil {
		return nil
	}
	defer k.Close()
	names, _ := k.ReadValueNames(-1)
	var out []keyEnv
	for _, n := range names {
		if v, _, err := k.GetStringValue(n); err == nil { // REG_SZ / REG_EXPAND_SZ only
			out = append(out, keyEnv{Scope: scope, User: user, Name: n, Value: v})
		}
	}
	return out
}
