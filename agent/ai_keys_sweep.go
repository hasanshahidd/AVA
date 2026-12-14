package main

// The keys sweep: a bounded walk of every user home and, on Windows, every fixed drive's root, so a key in a
// project's .env or source file (C:\bankproject\.env, ~/work/app/config.py) is found, not only the fixed AI tool
// files. Limits and the file / folder lists live in ai_keys_rules.json ("sweep"). Same matchers, same
// fingerprint-only items as keysScan; where = the file's full path.

import (
	"io/fs"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

type keysSweepRules struct {
	MaxFiles     int      `json:"max_files"`
	MaxDepth     int      `json:"max_depth"`
	MaxSeconds   int      `json:"max_seconds"`
	Files        []string `json:"files"`
	CodeFiles    []string `json:"code_files"`
	SkipDirs     []string `json:"skip_dirs"`
	SkipRootDirs []string `json:"skip_root_dirs"`
}

// keysSweepRoot: one folder to walk; User "" = not a profile (a drive root): its items are machine scope.
type keysSweepRoot struct{ Dir, User string }

// keysMaxItems: the server refuses a push of more items (grc.modules.ai_keys.service.MAX_ITEMS).
const keysMaxItems = 500

var (
	keysSkipDirs     = keysLowerSet(keysR.Sweep.SkipDirs)
	keysSkipRootDirs = keysLowerSet(keysR.Sweep.SkipRootDirs)
	// mirror of the server's _secretish / MAX_WHERE check: a path it would refuse would refuse the whole push
	keysSrvPrefixed = regexp.MustCompile(`(^|[^A-Za-z0-9])(sk-|sk_|gsk_|xai-|hf_|AIza|pk-|rk-)[A-Za-z0-9_-]{12,}`)
	keysSrvRun      = regexp.MustCompile(`[A-Za-z0-9_-]{32,}`)
	keysHasLower    = regexp.MustCompile(`[a-z]`)
	keysHasUpper    = regexp.MustCompile(`[A-Z]`)
	keysHasDigit    = regexp.MustCompile(`[0-9]`)
)

func keysLowerSet(list []string) map[string]bool {
	out := map[string]bool{}
	for _, s := range list {
		out[strings.ToLower(s)] = true
	}
	return out
}

func keysServerRefuses(where string) bool {
	if len(where) > 500 || keysSrvPrefixed.MatchString(where) {
		return true
	}
	for _, r := range keysSrvRun.FindAllString(where, -1) {
		if keysHasLower.MatchString(r) && keysHasUpper.MatchString(r) && keysHasDigit.MatchString(r) {
			return true
		}
	}
	return false
}

// keysSweepWanted: whether a lower-case file name matches one of the globs.
func keysSweepWanted(name string, globs []string) bool {
	for _, g := range globs {
		if ok, _ := filepath.Match(g, name); ok {
			return true
		}
	}
	return false
}

// keysSweepRoots: every home (its user), then on Windows every fixed drive's root.
func keysSweepRoots(goos string, homes []aiHome) []keysSweepRoot {
	var out []keysSweepRoot
	for _, h := range homes {
		out = append(out, keysSweepRoot{Dir: h.Dir, User: h.User})
	}
	if goos == "windows" {
		for _, d := range keysFixedDrives() {
			out = append(out, keysSweepRoot{Dir: d})
		}
	}
	return out
}

// keysSweep walks the roots within the rules' caps. skip: files already read (aiNormPath form), not read again.
// A root inside another root is walked once, as itself (a profile under C:\ keeps its user). Each root gets an
// equal share of what is left of the files and the time, so a huge home cannot starve C:\'s project folders.
// Config and secret files (files) are read while walking; source code (code_files) after every walk, with the
// files and time left: reading is the slow part, and a .env is far likelier to hold a key than a .py.
func keysSweep(roots []keysSweepRoot, skip map[string]bool, maxFiles, maxDepth int, budget time.Duration) []keyItem {
	deadline := time.Now().Add(budget)
	isRoot := map[string]bool{}
	for _, r := range roots {
		isRoot[aiNormPath(r.Dir)] = true
	}
	var items []keyItem
	type queued struct{ path, scope, user string }
	var code []queued
	files := 0
	read := func(p, scope, user string) {
		files++
		if text := keysReadText(p); text != "" {
			items = append(items, keysItems(text, "file", p, scope, user, "")...)
		}
	}
	for i, r := range roots {
		now, left := time.Now(), len(roots)-i
		if files >= maxFiles || now.After(deadline) {
			break
		}
		rootFiles, rootDeadline := files+(maxFiles-files+left-1)/left, now.Add(deadline.Sub(now)/time.Duration(left))
		scope := "machine"
		if r.User != "" {
			scope = "user"
		}
		_ = filepath.WalkDir(r.Dir, func(p string, d fs.DirEntry, err error) error {
			if err != nil {
				return nil // unreadable: WalkDir already skips it
			}
			if files >= rootFiles || time.Now().After(rootDeadline) {
				return fs.SkipAll
			}
			if p == r.Dir {
				return nil
			}
			rel, _ := filepath.Rel(r.Dir, p)
			depth := strings.Count(rel, string(filepath.Separator)) + 1
			name := strings.ToLower(d.Name())
			t := d.Type()
			if d.IsDir() { // symlinks and junctions are never IsDir, so never entered
				if depth >= maxDepth || keysSkipDirs[name] || (depth == 1 && keysSkipRootDirs[name]) ||
					isRoot[aiNormPath(p)] || keysCloudOnly(d) {
					return fs.SkipDir
				}
				return nil
			}
			want, isCode := keysSweepWanted(name, keysR.Sweep.Files), false
			if !want && len(code) < maxFiles {
				want, isCode = keysSweepWanted(name, keysR.Sweep.CodeFiles), true
			}
			if !want || t&^keysIrregularOK != 0 || skip[aiNormPath(p)] || keysCloudOnly(d) || keysServerRefuses(p) {
				return nil
			}
			if info, err := d.Info(); err != nil || info.Size() > keysR.MaxBytes {
				return nil
			}
			if isCode {
				code = append(code, queued{p, scope, r.User})
			} else {
				read(p, scope, r.User)
			}
			return nil
		})
	}
	for _, q := range code {
		if files >= maxFiles || time.Now().After(deadline) {
			break
		}
		read(q.path, q.scope, q.user)
	}
	return items
}

// keysFixedPaths: the fixed-list files of every home, so the sweep does not report them a second time.
func keysFixedPaths(goos string, homes []aiHome) map[string]bool {
	out := map[string]bool{}
	for _, h := range homes {
		for _, f := range keysOSFiles(goos) {
			out[aiNormPath(filepath.Join(h.Dir, filepath.FromSlash(f.Path)))] = true
		}
	}
	return out
}
