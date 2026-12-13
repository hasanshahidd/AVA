//go:build windows

package main

import (
	"os"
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
