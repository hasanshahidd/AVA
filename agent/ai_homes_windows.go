//go:build windows

package main

import (
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/windows/registry"
)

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
