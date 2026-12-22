//go:build !windows

package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
)

// Where the browsers read machine policy on Linux. Tests point brRoot at a temp folder.
var brRoot = "/"

type brFileTarget struct {
	browser string
	dir     string   // the browser's managed-policy folder
	present []string // any of these existing means the browser is installed
}

func brLinuxTargets() []brFileTarget {
	return []brFileTarget{
		{"Chrome", "etc/opt/chrome/policies/managed", []string{"opt/google/chrome"}},
		{"Edge", "etc/opt/edge/policies/managed", []string{"opt/microsoft/msedge"}},
		{"Chromium", "etc/chromium/policies/managed", []string{"usr/lib/chromium", "usr/lib/chromium-browser", "usr/bin/chromium"}},
	}
}

const brMacNote = "On a Mac, Chrome and Edge take policy only from a device management (MDM) profile; nothing was changed."

// brApply (Linux): our own policy file in each installed Chromium-family browser's managed folder (removed when
// nothing is wanted); Firefox: policies.json only when there is none or it is the one CAIVA wrote (a marker file
// beside it holds its hash), never someone else's.
func brApply(want []brWant, prefix string) []brResult {
	if runtime.GOOS == "darwin" {
		return brResults(want, nil, false, brMacNote)
	}
	file := strings.ToLower(strings.TrimSuffix(prefix, "-")) + ".json"
	ext, dom := brLists(want)
	done := map[string]error{}
	for _, t := range brLinuxTargets() {
		path := filepath.Join(brRoot, t.dir, file)
		if len(want) == 0 {
			_ = os.Remove(path)
			continue
		}
		if !brAnyExists(t.present) {
			_ = os.Remove(path)
			continue
		}
		// only the lists with values: Chrome does not merge one policy across files, so an empty list of ours could
		// replace the organization's own; a list the organization sets in its own file is left to them
		pol := map[string][]string{}
		if len(ext) > 0 {
			pol["ExtensionInstallBlocklist"] = ext
		}
		if len(dom) > 0 {
			pol["URLBlocklist"] = dom
		}
		if other := brOtherFileSets(filepath.Dir(path), file, pol); other != "" {
			_ = os.Remove(path)
			done[t.browser] = errors.New("it has its own " + other + " policy; add these there")
			continue
		}
		if len(pol) == 0 {
			_ = os.Remove(path)
			continue
		}
		body, _ := json.MarshalIndent(pol, "", "  ")
		done[t.browser] = brWrite(path, body)
	}
	firefox := false
	if brAnyExists([]string{"usr/lib/firefox", "usr/lib64/firefox", "usr/bin/firefox"}) || len(want) == 0 {
		err := brFirefox(dom, filepath.Join(brRoot, "etc/firefox/policies"), strings.ToLower(prefix)+"browser")
		if len(want) > 0 {
			done["Firefox"], firefox = err, true
		}
	}
	return brResults(want, done, firefox, "")
}

// brOtherFileSets: the first of our policies that another file in the managed folder also sets, or "".
func brOtherFileSets(dir, ours string, pol map[string][]string) string {
	entries, _ := os.ReadDir(dir)
	for _, e := range entries {
		if e.Name() == ours || !strings.HasSuffix(e.Name(), ".json") {
			continue
		}
		b, err := os.ReadFile(filepath.Join(dir, e.Name()))
		if err != nil {
			continue
		}
		for _, k := range []string{"ExtensionInstallBlocklist", "URLBlocklist"} {
			if _, ok := pol[k]; ok && strings.Contains(string(b), `"`+k+`"`) {
				return k
			}
		}
	}
	return ""
}

func brAnyExists(paths []string) bool {
	for _, p := range paths {
		if _, err := os.Stat(filepath.Join(brRoot, p)); err == nil {
			return true
		}
	}
	return false
}

func brWrite(path string, body []byte) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	tmp := path + ".tmp"
	_ = os.Remove(tmp)
	// as root: never follow a link someone left at the temp name
	f, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o644)
	if err != nil {
		return err
	}
	_, err = f.Write(body)
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return os.Rename(tmp, path)
}

func brFirefox(domains []string, dir, marker string) error {
	path, mark := filepath.Join(dir, "policies.json"), filepath.Join(dir, "."+marker)
	cur, err := os.ReadFile(path)
	ours := false
	if err == nil {
		m, _ := os.ReadFile(mark)
		sum := sha256.Sum256(cur)
		ours = strings.TrimSpace(string(m)) == hex.EncodeToString(sum[:])
		if !ours {
			if len(domains) == 0 {
				return nil
			}
			return errors.New("it has its own policy file; add these sites there")
		}
	}
	if len(domains) == 0 {
		if ours {
			_ = os.Remove(path)
			_ = os.Remove(mark)
		}
		return nil
	}
	body, _ := json.MarshalIndent(map[string]any{"policies": map[string]any{
		"WebsiteFilter": map[string][]string{"Block": brFirefoxPatterns(domains)}}}, "", "  ")
	if err := brWrite(path, body); err != nil {
		return err
	}
	sum := sha256.Sum256(body)
	return brWrite(mark, []byte(hex.EncodeToString(sum[:])))
}
