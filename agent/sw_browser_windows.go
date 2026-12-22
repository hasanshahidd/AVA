//go:build windows

package main

import (
	"errors"
	"sort"
	"strings"

	"golang.org/x/sys/windows/registry"
)

// Where the browsers read machine policy. Tests point these at HKCU and a test path.
var (
	brWinRoot = registry.LOCAL_MACHINE
	brWinBase = `SOFTWARE`
)

type brList struct {
	browser, path string
	values        func(ext, dom []string) []string
}

func brWinLists() []brList {
	ext := func(e, _ []string) []string { return e }
	dom := func(_, d []string) []string { return d }
	ff := func(_, d []string) []string { return brFirefoxPatterns(d) }
	p := brWinBase + `\Policies\`
	return []brList{
		{"Chrome", p + `Google\Chrome\ExtensionInstallBlocklist`, ext},
		{"Chrome", p + `Google\Chrome\URLBlocklist`, dom},
		{"Edge", p + `Microsoft\Edge\ExtensionInstallBlocklist`, ext},
		{"Edge", p + `Microsoft\Edge\URLBlocklist`, dom},
		{"Firefox", p + `Mozilla\Firefox\WebsiteFilter\Block`, ff},
	}
}

// brApply (Windows): set the wanted values in each list, remove only the values CAIVA added before. The record of
// ours is a registry value on the PC (lines "list path|value name|data"), read and written by the agentless script too.
func brApply(want []brWant, prefix string) []brResult {
	recPath := brWinBase + `\` + prefix + `browser`
	ours := brWinRecord(recPath)
	ext, dom := brLists(want)
	done := map[string]error{}
	var rec []string
	firefox := false
	for _, l := range brWinLists() {
		wanted := l.values(ext, dom)
		if len(wanted) == 0 && len(ours[l.path]) == 0 {
			continue
		}
		next, err := brWinList(l.path, ours[l.path], wanted)
		for name, data := range next {
			rec = append(rec, l.path+"|"+name+"|"+data)
		}
		if len(want) > 0 {
			if l.browser == "Firefox" {
				firefox = true
			}
			if done[l.browser] == nil {
				done[l.browser] = err
			}
		}
	}
	sort.Strings(rec)
	if err := brWinSaveRecord(recPath, rec); err != nil {
		for b := range done {
			if done[b] == nil {
				done[b] = errors.New("CAIVA's record could not be saved: " + err.Error())
			}
		}
	}
	return brResults(want, done, firefox, "")
}

func brWinRecord(path string) map[string]map[string]string {
	out := map[string]map[string]string{}
	k, err := registry.OpenKey(brWinRoot, path, registry.QUERY_VALUE|registry.WOW64_64KEY)
	if err != nil {
		return out
	}
	defer k.Close()
	lines, _, _ := k.GetStringsValue("ours")
	for _, line := range lines {
		parts := strings.SplitN(line, "|", 3)
		if len(parts) != 3 {
			continue
		}
		if out[parts[0]] == nil {
			out[parts[0]] = map[string]string{}
		}
		out[parts[0]][parts[1]] = parts[2]
	}
	return out
}

func brWinSaveRecord(path string, rec []string) error {
	if len(rec) == 0 {
		err := registry.DeleteKey(brWinRoot, path)
		if err != nil && !errors.Is(err, registry.ErrNotExist) {
			return err
		}
		return nil
	}
	k, _, err := registry.CreateKey(brWinRoot, path, registry.SET_VALUE|registry.WOW64_64KEY)
	if err != nil {
		return err
	}
	defer k.Close()
	return k.SetStringsValue("ours", rec)
}

// brWinList: one numbered list; returns the record of ours after the change.
func brWinList(path string, ours map[string]string, wanted []string) (map[string]string, error) {
	k, _, err := registry.CreateKey(brWinRoot, path, registry.QUERY_VALUE|registry.SET_VALUE|registry.WOW64_64KEY)
	if err != nil {
		return ours, err
	}
	defer k.Close()
	names, err := k.ReadValueNames(-1)
	if err != nil {
		return ours, err
	}
	existing := map[string]string{}
	for _, n := range names {
		v, _, err := k.GetStringValue(n)
		if err != nil {
			v = "\x00" // not a string: still the organization's name, never reused
		}
		existing[n] = v
	}
	del, add, next := brPlanList(existing, ours, wanted)
	var firstErr error
	for _, n := range del {
		if err := k.DeleteValue(n); err != nil && firstErr == nil {
			firstErr, next[n] = err, ours[n]
		}
	}
	for n, v := range add {
		if err := k.SetStringValue(n, v); err != nil {
			delete(next, n)
			if firstErr == nil {
				firstErr = err
			}
		}
	}
	return next, firstErr
}
