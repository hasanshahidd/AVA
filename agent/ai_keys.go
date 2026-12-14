package main

// AI provider API keys on this PC: environment variables, a FIXED list of AI tool config files per user, and a
// bounded sweep of the homes and fixed drives (ai_keys_sweep.go), read with the rules in ai_keys_rules.json (the
// agentless reader builds its scripts from the same file). Only a fingerprint (first 32 hex of SHA-256) and the last
// 4 characters ever leave the PC. Pushed with each hourly report, in the background, as the full current set for
// this host (POST /api/agents/ai-keys).

import (
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"sync/atomic"
	"time"

	"avaagent/collectors"
)

//go:embed ai_keys_rules.json
var keysRulesJSON []byte

type keysFile struct {
	Path string `json:"path"`
	App  string `json:"app"`
	Only string `json:"only"`
}

type keysRules struct {
	Token       string                `json:"token"`
	Providers   [][2]string           `json:"providers"`
	Named       map[string]string     `json:"named"`
	NamedRe     string                `json:"named_re"`
	Words       []string              `json:"placeholder_words"`
	MinDistinct int                   `json:"min_distinct"`
	MaxBytes    int64                 `json:"max_bytes"`
	Files       map[string][]keysFile `json:"files"`
	Sweep       keysSweepRules        `json:"sweep"`
	UnixEnv     struct {
		Machine string   `json:"machine"`
		User    []string `json:"user"`
	} `json:"unix_env"`
}

type keysProv struct {
	name string
	re   *regexp.Regexp
}

var (
	keysR       = keysLoadRules()
	keysTokenRe = regexp.MustCompile(keysR.Token)
	keysNamedRe = regexp.MustCompile("(?i)" + keysR.NamedRe)
	keysTailRe  = regexp.MustCompile(`[A-Za-z0-9_-]+$`)
	keysProvs   = func() []keysProv {
		var out []keysProv
		for _, p := range keysR.Providers {
			out = append(out, keysProv{p[0], regexp.MustCompile(p[1])})
		}
		return out
	}()
	keysOnly = map[string]*regexp.Regexp{}
	// unix env lines: /etc/environment NAME=value (export optional), the users' shell files export lines only
	keysEtcLine = regexp.MustCompile(`^[ \t]*(export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*=.*)$`)
	keysRcLine  = regexp.MustCompile(`^[ \t]*export[ \t]+([A-Za-z_][A-Za-z0-9_]*=.*)$`)
)

func keysLoadRules() keysRules {
	var r keysRules
	if err := json.Unmarshal(keysRulesJSON, &r); err != nil {
		panic("ai_keys_rules.json: " + err.Error())
	}
	return r
}

func init() {
	for _, list := range keysR.Files {
		for _, f := range list {
			if f.Only != "" {
				keysOnly[f.Only] = regexp.MustCompile(f.Only)
			}
		}
	}
}

// keyItem: one key sighting as the server stores it (never the key itself).
type keyItem struct {
	Provider string  `json:"provider"`
	FP       string  `json:"fp"`
	Hint     string  `json:"hint"`
	Kind     string  `json:"kind"`  // env | file
	Where    string  `json:"where"` // variable name, or "~/<path>"
	Scope    string  `json:"scope"` // user | machine
	User     *string `json:"user"`
	App      *string `json:"app"`
}

// keyEnv: one environment variable as set on the PC (registry / /etc/environment / shell files).
type keyEnv struct{ Scope, User, Name, Value string }

type keyHit struct{ provider, key string }

func keysPlaceholder(k string) bool {
	low := strings.ToLower(k)
	for _, w := range keysR.Words {
		if strings.Contains(low, w) {
			return true
		}
	}
	seen := map[rune]bool{}
	for _, c := range k {
		if (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') {
			seen[c] = true
		}
	}
	return len(seen) < keysR.MinDistinct
}

// keysClassify: the provider of a token ("" = none: not a key, a form we do not report, or a placeholder).
// matched: some provider pattern (even the "" one) matched.
func keysClassify(tok string) (prov string, matched bool) {
	for _, p := range keysProvs {
		if p.re.MatchString(tok) {
			if p.name == "" || keysPlaceholder(tok) {
				return "", true
			}
			return p.name, true
		}
	}
	return "", false
}

// keysFind: the keys in one text (see the rules' _doc: named matches first, then every token).
func keysFind(text string) []keyHit {
	var out []keyHit
	for _, m := range keysNamedRe.FindAllString(text, -1) {
		name := strings.ToUpper(m[:strings.IndexAny(m, "\"' \t=:")])
		key := keysTailRe.FindString(m)
		if _, matched := keysClassify(key); matched || keysPlaceholder(key) {
			continue
		}
		out = append(out, keyHit{keysR.Named[name], key})
	}
	for _, tok := range keysTokenRe.FindAllString(text, -1) {
		if p, _ := keysClassify(tok); p != "" {
			out = append(out, keyHit{p, tok})
		}
	}
	return out
}

func keysFP(k string) (string, string) {
	s := sha256.Sum256([]byte(k))
	return hex.EncodeToString(s[:])[:32], k[len(k)-4:]
}

func keysStrPtr(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

func keysItems(text, kind, where, scope, user, app string) []keyItem {
	var out []keyItem
	for _, h := range keysFind(text) {
		fp, hint := keysFP(h.key)
		out = append(out, keyItem{Provider: h.provider, FP: fp, Hint: hint, Kind: kind, Where: where, Scope: scope,
			User: keysStrPtr(user), App: keysStrPtr(app)})
	}
	return out
}

// keysReadText: the first max_bytes of a regular file ("" when absent, a folder or unreadable).
func keysReadText(p string) string {
	st, err := os.Stat(p)
	if err != nil || !st.Mode().IsRegular() {
		return ""
	}
	f, err := os.Open(p)
	if err != nil {
		return ""
	}
	defer f.Close()
	b, _ := io.ReadAll(io.LimitReader(f, keysR.MaxBytes))
	return string(b)
}

// keysOSFiles: the fixed file list of an OS ("windows", "linux", "darwin").
func keysOSFiles(goos string) []keysFile {
	return append(append([]keysFile{}, keysR.Files["all"]...), keysR.Files[goos]...)
}

// keysScan: every key in env and in the fixed files of each home, sorted, one per (fp, kind, where).
func keysScan(goos string, homes []aiHome, env []keyEnv) []keyItem {
	var items []keyItem
	for _, e := range env {
		items = append(items, keysItems(e.Name+"="+e.Value, "env", e.Name, e.Scope, e.User, "")...)
	}
	for _, h := range homes {
		for _, f := range keysOSFiles(goos) {
			text := keysReadText(filepath.Join(h.Dir, filepath.FromSlash(f.Path)))
			if text == "" {
				continue
			}
			if re := keysOnly[f.Only]; re != nil {
				text = strings.Join(re.FindAllString(text, -1), "\n")
			}
			items = append(items, keysItems(text, "file", "~/"+f.Path, "user", h.User, f.App)...)
		}
	}
	return keysDedupe(items)
}

func keysDedupe(items []keyItem) []keyItem {
	str := func(p *string) string {
		if p == nil {
			return ""
		}
		return *p
	}
	sort.SliceStable(items, func(i, j int) bool {
		a, b := items[i], items[j]
		ka := []string{a.Kind, a.Where, a.FP, a.Scope, str(a.User)}
		kb := []string{b.Kind, b.Where, b.FP, b.Scope, str(b.User)}
		for n := range ka {
			if ka[n] != kb[n] {
				return ka[n] < kb[n]
			}
		}
		return false
	})
	out := []keyItem{}
	seen := map[string]bool{}
	for _, it := range items {
		k := it.FP + "\x00" + it.Kind + "\x00" + it.Where
		if !seen[k] {
			seen[k] = true
			out = append(out, it)
		}
	}
	return out
}

// keysEnvLines: NAME=value lines of a file (etc: /etc/environment form, else shell-file export lines).
func keysEnvLines(p string, etc bool) []keyEnv {
	var out []keyEnv
	for _, line := range strings.Split(keysReadText(p), "\n") {
		line = strings.TrimRight(line, "\r")
		var kv string
		if etc {
			if m := keysEtcLine.FindStringSubmatch(line); m != nil {
				kv = m[2]
			}
		} else if m := keysRcLine.FindStringSubmatch(line); m != nil {
			kv = m[1]
		}
		if i := strings.Index(kv, "="); i > 0 {
			out = append(out, keyEnv{Name: kv[:i], Value: kv[i+1:]})
		}
	}
	return out
}

// keysUnixEnv: /etc/environment (machine) and each user's shell files (user).
func keysUnixEnv(etc string, homes []aiHome) []keyEnv {
	var out []keyEnv
	for _, e := range keysEnvLines(etc, true) {
		e.Scope = "machine"
		out = append(out, e)
	}
	for _, h := range homes {
		for _, rc := range keysR.UnixEnv.User {
			for _, e := range keysEnvLines(filepath.Join(h.Dir, rc), false) {
				e.Scope, e.User = "user", h.User
				out = append(out, e)
			}
		}
	}
	return out
}

// keysCollect: this PC's key sightings.
func keysCollect() []keyItem {
	goos := usageOS()
	homes := aiHomes(runtime.GOOS)
	var env []keyEnv
	if goos == "windows" {
		env = keysWinEnv()
	} else {
		env = keysUnixEnv(keysR.UnixEnv.Machine, homes)
	}
	sw := keysR.Sweep
	items := append(keysScan(goos, homes, env), keysSweep(keysSweepRoots(goos, homes), keysFixedPaths(goos, homes),
		sw.MaxFiles, sw.MaxDepth, time.Duration(sw.MaxSeconds)*time.Second)...)
	items = keysDedupe(items)
	if len(items) > keysMaxItems { // shortcut: past the server's cap the rest (by kind, path) is left out
		items = items[:keysMaxItems]
	}
	return items
}

// keysRunning: one keys read at a time; the hourly report starts it in the background (the sweep takes up to
// max_seconds) so the heartbeat never waits on it.
var keysRunning atomic.Bool

func keysStart(apiToken string) {
	if !keysRunning.CompareAndSwap(false, true) {
		return
	}
	go func() {
		defer keysRunning.Store(false)
		keysRun(apiToken)
	}()
}

// keysRun pushes the full current set; skipped (like the AI sweep) while AI discovery is off for the tenant.
func keysRun(apiToken string) {
	defer func() {
		if r := recover(); r != nil {
			fmt.Fprintln(os.Stderr, "AI keys: panic:", r)
		}
	}()
	b, err := os.ReadFile(aiCataloguePath())
	if err != nil {
		return
	}
	if c, err := collectors.ParseCatalogue(b); err != nil || !c.On() {
		return
	}
	rb, code, err := post(base()+"/api/agents/ai-keys", apiToken, map[string]any{
		"scanned_at": time.Now().UTC().Format(time.RFC3339), "items": keysCollect()})
	if err != nil {
		fmt.Fprintln(os.Stderr, "AI keys:", err)
	} else if code != 200 {
		fmt.Fprintf(os.Stderr, "AI keys: push refused (%d): %.200s\n", code, string(rb))
	}
}
