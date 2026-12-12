package main

// AI usage: the new lines of the AI programs' own session files (Claude Code, Codex, ...), sent to the server every
// few minutes. WHICH files and WHICH fields come from the server (the "usage" block of the AI catalogue), so a new
// program needs a server change only; the server reads the lines (grc/modules/ai_observability/local_usage.py).
// The read position per file is kept next to the agent state; a chunk is only marked read once the server stored it.

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync/atomic"
	"time"
)

const (
	usageRunBudget  = 3 * time.Minute // per run (runs every 5 minutes)
	usageReadBudget = 96 << 20        // raw bytes read per run
	usagePushBytes  = 2 << 20         // sliced lines per push
	usageMaxLine    = 8 << 20         // one line may be this long; longer ones are skipped
	usageMaxFiles   = 20000
)

type usageSource struct {
	Key    string              `json:"key"`
	Globs  []string            `json:"globs"`
	Roots  []string            `json:"roots"`
	Keep   map[string][]string `json:"keep"`
	Pick   []string            `json:"pick"`
	Drop   []string            `json:"drop"`
	Caps   map[string]int      `json:"caps"`
	dropOK map[string]bool
}

type usageSpec struct {
	Sources   []usageSource `json:"sources"`
	Since     string        `json:"since"`
	StringCap int           `json:"string_cap"`
}

type usageFile struct {
	src   *usageSource
	user  string
	path  string
	size  int64
	mtime time.Time
}

var usageRunning atomic.Bool

func usageStatePath() string { return filepath.Join(filepath.Dir(statePath()), "ai-usage-state.json") }

// usageSpecFromCache reads the "usage" block of the cached AI catalogue (fetched with each hourly report).
func usageSpecFromCache() *usageSpec {
	b, err := os.ReadFile(aiCataloguePath())
	if err != nil {
		return nil
	}
	var c struct {
		Enabled *bool      `json:"enabled"`
		Usage   *usageSpec `json:"usage"`
	}
	if json.Unmarshal(b, &c) != nil || (c.Enabled != nil && !*c.Enabled) || c.Usage == nil || len(c.Usage.Sources) == 0 {
		return nil
	}
	for i := range c.Usage.Sources {
		s := &c.Usage.Sources[i]
		s.dropOK = map[string]bool{}
		for _, d := range s.Drop {
			s.dropOK[d] = true
		}
	}
	if c.Usage.StringCap <= 0 {
		c.Usage.StringCap = 512
	}
	return c.Usage
}

// usageStart runs one usage pass in the background unless one is still running (it never delays CIS pickups).
func usageStart(apiToken string) {
	if !usageRunning.CompareAndSwap(false, true) {
		return
	}
	go func() {
		defer usageRunning.Store(false)
		defer func() {
			if r := recover(); r != nil {
				fmt.Fprintln(os.Stderr, "AI usage: panic:", r)
			}
		}()
		if err := usageRun(apiToken, time.Now().Add(usageRunBudget)); err != nil {
			fmt.Fprintln(os.Stderr, "AI usage:", err)
		}
	}()
}

// ─── finding the files ─────────────────────────────────────────────────────────

// usageMatch: rel ("a/b/c.jsonl", relative to the home, "/" separated) matches one of the "~/..." globs.
func usageMatch(rel string, globs []string) bool {
	for _, g := range globs {
		if ok, _ := path.Match(strings.TrimPrefix(g, "~/"), rel); ok {
			return true
		}
	}
	return false
}

func usageFiles(spec *usageSpec, homes []aiHome) []usageFile {
	since, _ := time.Parse(time.RFC3339, spec.Since)
	var out []usageFile
	for i := range spec.Sources {
		s := &spec.Sources[i]
		for _, h := range homes {
			for _, r := range s.Roots {
				root := filepath.Join(h.Dir, filepath.FromSlash(r))
				_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
					if err != nil || len(out) >= usageMaxFiles {
						return nil
					}
					if d.IsDir() || !strings.HasSuffix(d.Name(), ".jsonl") {
						return nil
					}
					rel, rerr := filepath.Rel(h.Dir, p)
					if rerr != nil || !usageMatch(filepath.ToSlash(rel), s.Globs) {
						return nil
					}
					info, ierr := d.Info()
					if ierr != nil || info.ModTime().Before(since) {
						return nil
					}
					out = append(out, usageFile{src: s, user: h.User, path: p, size: info.Size(), mtime: info.ModTime()})
					return nil
				})
			}
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].mtime.After(out[j].mtime) }) // newest first
	return out
}

// ─── shaping a line (mirror of local_usage.slim / kept) ───────────────────────

func usageKept(line map[string]any, s *usageSource) bool {
	for k, vals := range s.Keep {
		v, _ := line[k].(string)
		if !aiHasStr(vals, v) {
			return false
		}
	}
	return true
}

func usagePicked(p string, pick []string) bool {
	if len(pick) == 0 {
		return true
	}
	for _, a := range pick {
		if p == a || strings.HasPrefix(a, p+".") || strings.HasPrefix(p, a+".") {
			return true
		}
	}
	return false
}

// usageSlim mirrors local_usage.slim: a cap on a path also caps everything under it (a tool's input object).
func usageSlim(v any, s *usageSource, capN int, p string) any {
	if pc, ok := s.Caps[p]; ok && p != "" && pc < capN {
		capN = pc
	}
	switch x := v.(type) {
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, val := range x {
			q := k
			if p != "" {
				q = p + "." + k
			}
			if s.dropOK[q] || !usagePicked(q, s.Pick) {
				continue
			}
			out[k] = usageSlim(val, s, capN, q)
		}
		return out
	case []any:
		out := make([]any, len(x))
		for i, val := range x {
			out[i] = usageSlim(val, s, capN, p+".*")
		}
		return out
	case string:
		if len(x) > capN {
			return usageCut(x, capN)
		}
		return x
	}
	return v
}

// usageCut cuts s to at most n bytes without splitting a UTF-8 character.
func usageCut(s string, n int) string {
	for n > 0 && n < len(s) && (s[n]&0xC0) == 0x80 {
		n--
	}
	return s[:n]
}

// ─── reading ───────────────────────────────────────────────────────────────────

// usageReadLines reads whole lines from off, up to max bytes of shaped JSON. Returns the shaped lines and the new
// offset (after the last whole line). A trailing line without its newline is left for the next run.
func usageReadLines(f *usageFile, off int64, maxOut int, capN int) ([]json.RawMessage, int64, int, error) {
	fh, err := os.Open(f.path)
	if err != nil {
		return nil, off, 0, err
	}
	defer fh.Close()
	if _, err := fh.Seek(off, io.SeekStart); err != nil {
		return nil, off, 0, err
	}
	r := bufio.NewReaderSize(fh, 256<<10)
	var out []json.RawMessage
	outBytes, raw := 0, 0
	for outBytes < maxOut {
		line, n, skipped, err := usageLine(r)
		if err != nil { // EOF or a partial last line: stop before it
			break
		}
		off += int64(n)
		raw += n
		if skipped {
			continue
		}
		var m map[string]any
		dec := json.NewDecoder(bytes.NewReader(line))
		dec.UseNumber()
		if dec.Decode(&m) != nil || !usageKept(m, f.src) {
			continue
		}
		b, err := json.Marshal(usageSlim(m, f.src, capN, ""))
		if err != nil {
			continue
		}
		out = append(out, b)
		outBytes += len(b)
	}
	return out, off, raw, nil
}

// usageLine returns one line (without its newline), the bytes it took and whether it was skipped (too long).
// Any error (io.EOF included) means no whole line was available.
func usageLine(r *bufio.Reader) ([]byte, int, bool, error) {
	var buf []byte
	n, skipped := 0, false
	for {
		part, err := r.ReadSlice('\n')
		n += len(part)
		if !skipped {
			if len(buf)+len(part) > usageMaxLine {
				skipped, buf = true, nil
			} else {
				buf = append(buf, part...)
			}
		}
		if err == nil {
			return bytes.TrimRight(buf, "\r\n"), n, skipped, nil
		}
		if !errors.Is(err, bufio.ErrBufferFull) {
			return nil, 0, false, err
		}
	}
}

// ─── one run ───────────────────────────────────────────────────────────────────

type usagePushFile struct {
	Key   string            `json:"key"`
	User  string            `json:"user"`
	Path  string            `json:"path"`
	Lines []json.RawMessage `json:"lines"`
}

func usageLoadState() map[string]int64 {
	st := map[string]int64{}
	if b, err := os.ReadFile(usageStatePath()); err == nil {
		_ = json.Unmarshal(b, &st)
	}
	return st
}

func usageSaveState(st map[string]int64) {
	b, _ := json.Marshal(st)
	tmp := usageStatePath() + ".tmp"
	if os.WriteFile(tmp, b, 0o600) == nil {
		_ = os.Rename(tmp, usageStatePath())
	}
}

func usageProgress(files []usageFile, st map[string]int64, unreadable map[string]bool) map[string]map[string]int64 {
	out := map[string]map[string]int64{}
	for _, f := range files {
		if unreadable[f.path] { // left out: the bar can reach 100%
			continue
		}
		d := out[f.src.Key]
		if d == nil {
			d = map[string]int64{}
			out[f.src.Key] = d
		}
		done := st[f.path]
		if done > f.size {
			done = f.size
		}
		d["total"] += f.size
		d["done"] += done
		d["files"]++
	}
	return out
}

func usageRun(apiToken string, deadline time.Time) error {
	spec := usageSpecFromCache()
	if spec == nil {
		return nil
	}
	files := usageFiles(spec, aiHomes(runtime.GOOS))
	st := usageLoadState()
	live := map[string]bool{}
	for _, f := range files {
		live[f.path] = true
		if st[f.path] > f.size {
			st[f.path] = 0 // rewritten: read again (the server ignores what it already has)
		}
	}
	for p := range st { // gone, or older than the history window
		if !live[p] {
			delete(st, p)
		}
	}
	unreadable := map[string]bool{}
	var pending []usagePushFile
	pendingBytes, readTotal, pushed := 0, 0, false
	newPos := map[string]int64{}
	flush := func() error {
		next := map[string]int64{}
		for k, v := range st {
			next[k] = v
		}
		for k, v := range newPos {
			next[k] = v
		}
		rb, code, err := post(base()+"/api/agents/ai-usage", apiToken, map[string]any{
			"files": pending, "progress": usageProgress(files, next, unreadable)})
		if err != nil {
			return err
		}
		if code != 200 {
			return fmt.Errorf("push refused (%d): %.200s", code, string(rb))
		}
		st, newPos, pending, pendingBytes, pushed = next, map[string]int64{}, nil, 0, true
		usageSaveState(st)
		return nil
	}
	cur := func(p string) int64 {
		if v, ok := newPos[p]; ok {
			return v
		}
		return st[p]
	}
	for _, f := range files {
		for cur(f.path) < f.size && readTotal < usageReadBudget && time.Now().Before(deadline) {
			off := cur(f.path)
			lines, to, raw, err := usageReadLines(&f, off, usagePushBytes-pendingBytes, spec.StringCap)
			if err != nil {
				unreadable[f.path] = true
				break
			}
			if to == off {
				break // only a partial line so far
			}
			readTotal += raw
			newPos[f.path] = to
			pending = append(pending, usagePushFile{Key: f.src.Key, User: f.user, Path: f.path, Lines: lines})
			for _, l := range lines {
				pendingBytes += len(l)
			}
			if pendingBytes >= usagePushBytes {
				if err := flush(); err != nil {
					return err
				}
			}
			if to >= f.size {
				break
			}
		}
	}
	if len(pending) > 0 || !pushed && len(files) > 0 { // the rest, or just the progress when nothing was new
		return flush()
	}
	return nil
}
