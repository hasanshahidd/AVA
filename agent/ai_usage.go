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
	"os"
	"path"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"sync/atomic"
	"time"
)

const (
	usageRunBudget  = 3 * time.Minute // per pass (a pass a minute; back to back while one stopped at its budget)
	usageReadBudget = 256 << 20       // raw bytes read per pass
	usagePassPause  = 2 * time.Second // between back-to-back passes
	usagePushBytes  = 2 << 20         // sliced lines per push
	usageMaxLine    = 8 << 20         // one line may be this long; longer ones are skipped
	usageMaxFiles   = 20000
	usageWholeMax   = 32 << 20 // a whole-file (json) source without its own max_bytes
)

type usageQuery struct {
	Query  string `json:"query"`
	Cursor string `json:"cursor"`
}

// usageSource: one AI program. Kind: jsonl / markdown (new lines since the last read), json (the whole file again
// when it changed), sqlite (the rows of each query past its cursor, run on a copy of the database).
type usageSource struct {
	Key      string              `json:"key"`
	Kind     string              `json:"kind"`
	Globs    map[string][]string `json:"globs"` // per OS: windows / darwin / linux
	Roots    map[string][]string `json:"roots"`
	Keep     map[string][]string `json:"keep"`
	Pick     []string            `json:"pick"`
	Drop     []string            `json:"drop"`
	Caps     map[string]int      `json:"caps"`
	Queries  []usageQuery        `json:"queries"`
	MaxRows  int                 `json:"max_rows"`
	MaxBytes int64               `json:"max_bytes"`
	Header   bool                `json:"header"`   // the reader wants a {"$file": ...} first line (usageHeader)
	Siblings []string            `json:"siblings"` // small JSON files next to each file, sent in that header
	// RecentField: the line field holding its time (RFC 3339). A file whose unread part starts before the spec's
	// Recent is read from Recent on first (recent activity shows at once), the older part afterwards. Only for
	// sources whose lines stand alone (no header).
	RecentField string `json:"recent_field"`
	// Every: read one file of this source at most every this many seconds (a browser history changes all day long)
	Every  int `json:"every"`
	dropOK map[string]bool
}

type usageSpec struct {
	Sources   []usageSource `json:"sources"`
	Since     string        `json:"since"`
	StringCap int           `json:"string_cap"`
	Recent    string        `json:"recent"` // RFC 3339: read from here first (see RecentField)
}

type usageFile struct {
	src     *usageSource
	user    string
	path    string
	size    int64
	mtime   time.Time
	walSize int64 // sqlite: the -wal file next to the database (its recent writes)
	walTime time.Time
}

// usageOS: the spec's name for this OS (BSDs read like Linux).
func usageOS() string {
	if runtime.GOOS == "windows" || runtime.GOOS == "darwin" {
		return runtime.GOOS
	}
	return "linux"
}

// usageMarker changes whenever a whole-file or database source changed.
func usageMarker(f *usageFile) string {
	return fmt.Sprintf("%d:%d:%d:%d", f.size, f.mtime.Unix(), f.walSize, f.walTime.Unix())
}

var usageRunning atomic.Bool

// usageReadAt: when a file of a source with Every was last read to its end (only one pass runs at a time).
var usageReadAt = map[string]time.Time{}

// usageTooSoon: f's source reads at most every Every seconds and its last full read is more recent than that.
func usageTooSoon(f *usageFile, now time.Time) bool {
	return f.src.Every > 0 && now.Sub(usageReadAt[f.path]) < time.Duration(f.src.Every)*time.Second
}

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
		for { // back to back while a pass stopped at its budget: the last day, or days a user asked for
			more, err := usageRun(apiToken, time.Now().Add(usageRunBudget))
			if err != nil {
				fmt.Fprintln(os.Stderr, "AI usage:", err)
			}
			if err != nil || !more {
				return
			}
			time.Sleep(usagePassPause)
		}
	}()
}

// ─── finding the files ─────────────────────────────────────────────────────────

// usageMatch: rel ("a/b/c.jsonl", relative to the home, "/" separated) matches one of the "~/..." globs, segment
// by segment ("**" = any number of folders). Mirror of local_usage.match.
func usageMatch(rel string, globs []string) bool {
	parts := strings.Split(rel, "/")
	for _, g := range globs {
		if usageMatchParts(parts, strings.Split(strings.TrimPrefix(g, "~/"), "/")) {
			return true
		}
	}
	return false
}

func usageMatchParts(parts, gp []string) bool {
	if len(gp) == 0 {
		return len(parts) == 0
	}
	if gp[0] == "**" {
		for i := 0; i <= len(parts); i++ {
			if usageMatchParts(parts[i:], gp[1:]) {
				return true
			}
		}
		return false
	}
	if len(parts) == 0 {
		return false
	}
	ok, _ := path.Match(gp[0], parts[0])
	return ok && usageMatchParts(parts[1:], gp[1:])
}

// usageOpen opens p only if it is a regular file and was not swapped for a link since it was listed: the agent runs
// as root/SYSTEM inside users' folders, so a planted link must never make it read /etc/shadow, a device or a pipe.
func usageOpen(p string) (*os.File, error) {
	li, err := os.Lstat(p)
	if err != nil {
		return nil, err
	}
	if !li.Mode().IsRegular() {
		return nil, fmt.Errorf("%s is not a regular file", p)
	}
	fh, err := os.Open(p)
	if err != nil {
		return nil, err
	}
	fi, err := fh.Stat()
	if err != nil || !fi.Mode().IsRegular() || !os.SameFile(li, fi) {
		fh.Close()
		return nil, fmt.Errorf("%s changed while being opened", p)
	}
	return fh, nil
}

// usageGlob follows one glob from dir, folder by folder: a wildcard folder lists only the matching sub-folders, so a
// pattern under the home costs a few directory listings, never a walk of the whole disk. Links and junctions are
// never followed (the agent runs as root/SYSTEM inside users' folders); "**" is any number of folders.
func usageGlob(dir string, segs []string, out *[]string) {
	if len(*out) >= usageMaxFiles || len(segs) == 0 {
		return
	}
	seg := segs[0]
	if len(segs) == 1 { // the file name
		ents, err := os.ReadDir(dir)
		if err != nil {
			return
		}
		for _, e := range ents {
			if e.Type().IsRegular() && usageNameMatch(seg, e.Name()) && len(*out) < usageMaxFiles {
				*out = append(*out, filepath.Join(dir, e.Name()))
			}
		}
		return
	}
	if seg == "**" {
		usageGlob(dir, segs[1:], out) // no folder at all
	}
	if seg != "**" && !strings.ContainsAny(seg, "*?[") { // a plain folder name
		sub := filepath.Join(dir, seg)
		if fi, err := os.Lstat(sub); err == nil && fi.IsDir() {
			usageGlob(sub, segs[1:], out)
		}
		return
	}
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	for _, e := range ents {
		if !e.IsDir() { // a link or junction is not a directory entry here
			continue
		}
		if seg == "**" {
			usageGlob(filepath.Join(dir, e.Name()), segs, out)
		} else if usageNameMatch(seg, e.Name()) {
			usageGlob(filepath.Join(dir, e.Name()), segs[1:], out)
		}
	}
}

// usageNameMatch: one glob segment against one name (case-insensitive on Windows, like its file system).
func usageNameMatch(pattern, name string) bool {
	if runtime.GOOS == "windows" {
		pattern, name = strings.ToLower(pattern), strings.ToLower(name)
	}
	ok, _ := filepath.Match(pattern, name)
	return ok
}

func usageFiles(spec *usageSpec, homes []aiHome) []usageFile {
	since, _ := time.Parse(time.RFC3339, spec.Since)
	osName := usageOS()
	var out []usageFile
	seen := map[string]bool{}
	for i := range spec.Sources {
		s := &spec.Sources[i]
		for _, h := range homes {
			for _, g := range s.Globs[osName] {
				var paths []string
				usageGlob(h.Dir, strings.Split(strings.TrimPrefix(g, "~/"), "/"), &paths)
				for _, p := range paths {
					if seen[p] || len(out) >= usageMaxFiles {
						continue
					}
					info, err := os.Lstat(p)
					if err != nil || !info.Mode().IsRegular() {
						continue
					}
					f := usageFile{src: s, user: h.User, path: p, size: info.Size(), mtime: info.ModTime()}
					if s.Kind == "sqlite" {
						if w, werr := os.Lstat(p + "-wal"); werr == nil && w.Mode().IsRegular() {
							f.walSize, f.walTime = w.Size(), w.ModTime()
						}
					}
					if f.mtime.Before(since) && f.walTime.Before(since) {
						continue
					}
					seen[p] = true
					out = append(out, f)
				}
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
	if n >= len(s) {
		return s
	}
	for n > 0 && n < len(s) && (s[n]&0xC0) == 0x80 {
		n--
	}
	return s[:n]
}

// ─── reading ───────────────────────────────────────────────────────────────────

// usageReadLines reads whole lines from off, up to max bytes of shaped JSON. Returns the shaped lines and the new
// offset (after the last whole line). A trailing line without its newline is left for the next run.
func usageReadLines(f *usageFile, off, end int64, maxOut int, capN int) ([]json.RawMessage, int64, int, int64, error) {
	fh, err := usageOpen(f.path)
	if err != nil {
		return nil, off, 0, 0, err
	}
	defer fh.Close()
	if _, err := fh.Seek(off, io.SeekStart); err != nil {
		return nil, off, 0, 0, err
	}
	r := bufio.NewReaderSize(fh, 256<<10)
	var out []json.RawMessage
	outBytes, raw, lines := 0, 0, int64(0)
	for outBytes < maxOut && (end <= 0 || off < end) {
		line, n, skipped, err := usageLine(r)
		if err != nil { // EOF or a partial last line: stop before it
			break
		}
		off += int64(n)
		raw += n
		lines++
		if skipped {
			continue
		}
		if f.src.Kind == "markdown" { // a text line, as {"text": ...}
			b, _ := json.Marshal(map[string]string{"text": usageCut(strings.ToValidUTF8(string(line), "\uFFFD"), capN)})
			out = append(out, b)
			outBytes += len(b)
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
	return out, off, raw, lines, nil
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

// usageState: per file, the bytes read (lines) or the change marker (whole files, databases) and the database
// cursors ("<file>|<query>").
type usageState struct {
	Off  map[string]int64           `json:"off"`
	Line map[string]int64           `json:"line"` // lines before Off (the header's "line")
	Mark map[string]string          `json:"mark"`
	Cur  map[string]json.RawMessage `json:"cur"`
	Gap  map[string]usageGap        `json:"gap"`  // recent-first: the older part still to read
	Want string                     `json:"want"` // RFC 3339, from the server: a user asked for history back to here
}

// errUsageReset ends a run whose positions the server told it to drop; the next run reads the history again.
var errUsageReset = errors.New("AI usage: the server has none of this host's history, reading it again")

// errUsageReread ends a run whose server asked for some programs to be read again (their reading rules changed).
var errUsageReread = errors.New("AI usage: the server asked for some programs to be read again (new reading rules); next run reads them")

func usageLoadStateEmpty() usageState {
	return usageState{Off: map[string]int64{}, Line: map[string]int64{}, Mark: map[string]string{},
		Cur: map[string]json.RawMessage{}, Gap: map[string]usageGap{}}
}

func usageLoadState() usageState {
	st := usageState{}
	if b, err := os.ReadFile(usageStatePath()); err == nil {
		_ = json.Unmarshal(b, &st) // an older layout starts over (the server ignores what it already has)
	}
	if st.Off == nil {
		st.Off = map[string]int64{}
	}
	if st.Mark == nil {
		st.Mark = map[string]string{}
	}
	if st.Line == nil {
		st.Line = map[string]int64{}
	}
	if st.Cur == nil {
		st.Cur = map[string]json.RawMessage{}
	}
	if st.Gap == nil {
		st.Gap = map[string]usageGap{}
	}
	return st
}

func usageSaveState(st usageState) {
	b, _ := json.Marshal(st)
	tmp := usageStatePath() + ".tmp"
	if os.WriteFile(tmp, b, 0o600) == nil {
		_ = os.Rename(tmp, usageStatePath())
	}
}

// range / range_left: the days a user asked for (want). shortcut: a file changed since want counts whole, so a long
// session begun before it overstates the range's size (exact needs a time search per file); left stays exact.
func usageProgress(files []usageFile, off map[string]int64, gap map[string]usageGap, unreadable map[string]bool, want time.Time) map[string]map[string]int64 {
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
		done := off[f.path]
		if g, ok := gap[f.path]; ok {
			done -= g.unread() // the skipped older part is not read yet
		}
		if done > f.size {
			done = f.size
		}
		d["total"] += f.size
		d["done"] += done
		d["files"]++
		d["ahead"] += max(0, f.size-off[f.path]) // not read yet outside the older part: new and last-day activity
		if !want.IsZero() && !f.mtime.Before(want) {
			d["range"] += f.size
			d["range_left"] += max(0, f.size-off[f.path])
			if g, ok := gap[f.path]; ok && g.wanted(want) {
				d["range_left"] += g.unread()
			}
		}
	}
	return out
}

// usageWhole reads a whole-file source (kind json) as lines: one JSON document, a JSON array (one line per item) or
// JSON lines (VS Code's change log). nil lines and no error: nothing parses yet (caught mid-write: next run).
// Mirror of local_usage.whole_lines.
func usageWhole(f *usageFile, capN int) ([]json.RawMessage, error) {
	max := f.src.MaxBytes
	if max <= 0 {
		max = usageWholeMax
	}
	if f.size > max {
		return nil, fmt.Errorf("larger than %d bytes", max)
	}
	fh, err := usageOpen(f.path)
	if err != nil {
		return nil, err
	}
	b, err := io.ReadAll(io.LimitReader(fh, max+1))
	fh.Close()
	if err != nil {
		return nil, err
	}
	if int64(len(b)) > max {
		return nil, fmt.Errorf("grew past %d bytes", max)
	}
	b = bytes.ToValidUTF8(b, []byte("\uFFFD"))
	var docs []any
	if doc, ok := usageDecodeOne(b); ok {
		if arr, isArr := doc.([]any); isArr {
			docs = arr
		} else {
			docs = []any{doc}
		}
	} else {
		for _, raw := range bytes.Split(b, []byte("\n")) {
			if d, ok := usageDecodeOne(bytes.TrimRight(raw, "\r")); ok {
				docs = append(docs, d)
			}
		}
		if len(docs) == 0 {
			return nil, nil
		}
	}
	out := []json.RawMessage{}
	for _, d := range docs {
		m, ok := d.(map[string]any)
		if !ok || !usageKept(m, f.src) {
			continue
		}
		if line, err := json.Marshal(usageSlim(m, f.src, capN, "")); err == nil {
			out = append(out, line)
		}
	}
	return out, nil
}

// usageDecodeOne: b as exactly one JSON value (numbers kept as written), false if it is not that.
func usageDecodeOne(b []byte) (any, bool) {
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber()
	var v any
	if dec.Decode(&v) != nil {
		return nil, false
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, false // more after it: JSON lines, not one document
	}
	return v, true
}

// usageHeader: the {"$file": ...} first line for a source that asked for it: the chunk's first line number, the
// file's time and its small side files. Mirror of local_usage.header_line.
func usageHeader(f *usageFile, line int64, sibs map[string]map[string]any) []json.RawMessage {
	if !f.src.Header {
		return nil
	}
	if _, ok := sibs[f.path]; !ok {
		sibs[f.path] = usageSiblings(f)
	}
	b, err := json.Marshal(map[string]any{"$file": map[string]any{
		"line": line, "mtime": f.mtime.UTC().Format("2006-01-02T15:04:05.000000Z"), "siblings": sibs[f.path]}})
	if err != nil {
		return nil
	}
	return []json.RawMessage{b}
}

const usageSiblingMax = 256 << 10 // a side file larger than this is not sent

var usageSiblingName = regexp.MustCompile(`^(\.\./)?[A-Za-z0-9_{}][A-Za-z0-9_.{}-]*\.json$`)

// usageSiblings reads the source's side files next to f ("../workspace.json", "{stem}.json"), parsed.
func usageSiblings(f *usageFile) map[string]any {
	out := map[string]any{}
	name := filepath.Base(f.path)
	stem := name
	if i := strings.Index(name, "."); i >= 0 {
		stem = name[:i]
	}
	for _, n := range f.src.Siblings {
		if !usageSiblingName.MatchString(n) { // a plain .json beside the file or one folder up, never a path elsewhere
			continue
		}
		p := filepath.Join(filepath.Dir(f.path), filepath.FromSlash(strings.ReplaceAll(n, "{stem}", stem)))
		fh, err := usageOpen(p)
		if err != nil {
			continue
		}
		b, err := io.ReadAll(io.LimitReader(fh, usageSiblingMax+1))
		fh.Close()
		if err != nil || len(b) > usageSiblingMax {
			continue
		}
		if v, ok := usageDecodeOne(bytes.ToValidUTF8(b, []byte("\uFFFD"))); ok {
			switch v.(type) {
			case map[string]any, []any:
				out[n] = v
			}
		}
	}
	return out
}

func cloneState(st usageState) usageState {
	n := usageState{Off: map[string]int64{}, Line: map[string]int64{}, Mark: map[string]string{}, Cur: map[string]json.RawMessage{},
		Gap: map[string]usageGap{}, Want: st.Want}
	for k, v := range st.Gap {
		n.Gap[k] = v
	}
	for k, v := range st.Off {
		n.Off[k] = v
	}
	for k, v := range st.Line {
		n.Line[k] = v
	}
	for k, v := range st.Mark {
		n.Mark[k] = v
	}
	for k, v := range st.Cur {
		n.Cur[k] = v
	}
	return n
}

// usageRun reads one pass; more: it stopped at its byte or time budget, so another pass has more to read.
func usageRun(apiToken string, deadline time.Time) (bool, error) {
	spec := usageSpecFromCache()
	if spec == nil {
		return false, nil
	}
	files := usageFiles(spec, aiHomes(runtime.GOOS))
	// whole files and databases first: each is read only when it changed, so a long session-log backlog (read in
	// budgeted pieces) cannot keep them waiting; newest first within each group as before
	sort.SliceStable(files, func(i, j int) bool { return !usageLineKind(files[i].src) && usageLineKind(files[j].src) })
	st := usageLoadState()
	recent, _ := time.Parse(time.RFC3339, spec.Recent)
	resumed := len(st.Off)+len(st.Mark)+len(st.Cur) > 0 // positions from earlier runs: the server should hold that history
	want, _ := time.Parse(time.RFC3339, st.Want)
	live := map[string]bool{}
	for _, f := range files {
		live[f.path] = true
		if (f.src.Kind == "" || f.src.Kind == "jsonl" || f.src.Kind == "markdown") && st.Off[f.path] > f.size {
			st.Off[f.path], st.Line[f.path] = 0, 0 // rewritten: read again (the server ignores what it already has)
			delete(st.Gap, f.path)
		}
	}
	for p := range st.Off { // gone, or older than the history window
		if !live[p] {
			delete(st.Off, p)
			delete(st.Line, p)
			delete(st.Mark, p)
			delete(st.Gap, p)
		}
	}
	for k := range st.Cur {
		if i := strings.LastIndex(k, "|"); i < 0 || !live[k[:i]] {
			delete(st.Cur, k)
		}
	}
	unreadable := map[string]bool{}
	sibs := map[string]map[string]any{}
	var pending []usagePushFile
	pendingBytes, readTotal, pushed := 0, 0, false
	more := func() bool { return readTotal >= usageReadBudget || !time.Now().Before(deadline) }
	next := cloneState(st) // positions of what is pending; saved once the server stored it
	usageOlderByDate(files, &next, recent)
	flush := func() error {
		rb, code, err := post(base()+"/api/agents/ai-usage", apiToken, map[string]any{
			"files": pending, "progress": usageProgress(files, next.Off, next.Gap, unreadable, want), "resumed": resumed})
		if err != nil {
			return err
		}
		if code != 200 {
			return fmt.Errorf("push refused (%d): %.200s", code, string(rb))
		}
		var reply struct {
			Want  string `json:"want"`  // the next run fills older history back to here at full speed
			Reset bool   `json:"reset"` // the server holds none of this host's history (its asset was deleted): read again
			// programs whose reading rules changed: their files are read again from the start (the server keeps
			// one copy of each line, so nothing doubles)
			ResetKeys []string `json:"reset_keys"`
		}
		if json.Unmarshal(rb, &reply) == nil {
			next.Want = reply.Want
		}
		if reply.Reset {
			usageSaveState(usageLoadStateEmpty())
			return errUsageReset
		}
		if len(reply.ResetKeys) > 0 {
			usageSaveState(usageDropKeys(next, files, reply.ResetKeys))
			return errUsageReread
		}
		st, pending, pendingBytes, pushed = cloneState(next), nil, 0, true
		usageSaveState(st)
		return nil
	}
	add := func(f *usageFile, lines []json.RawMessage) error {
		pending = append(pending, usagePushFile{Key: f.src.Key, User: f.user, Path: f.path, Lines: lines})
		for _, l := range lines {
			pendingBytes += len(l)
		}
		if pendingBytes >= usagePushBytes {
			return flush()
		}
		return nil
	}
	for i := range files {
		f := &files[i]
		if readTotal >= usageReadBudget || !time.Now().Before(deadline) {
			break
		}
		switch f.src.Kind {
		case "json":
			if next.Mark[f.path] == usageMarker(f) {
				continue
			}
			lines, err := usageWhole(f, spec.StringCap)
			if err != nil {
				unreadable[f.path] = true
				continue
			}
			readTotal += int(f.size)
			if lines == nil {
				continue // caught mid-write: next run
			}
			next.Off[f.path], next.Mark[f.path] = f.size, usageMarker(f)
			if len(lines) > 0 {
				lines = append(usageHeader(f, 0, sibs), lines...)
			}
			if err := add(f, lines); err != nil {
				return false, err
			}
		case "sqlite":
			if next.Mark[f.path] == usageMarker(f) || usageTooSoon(f, time.Now()) {
				continue
			}
			rows, done, err := usageDBRows(f, next.Cur, spec.StringCap)
			if err != nil {
				unreadable[f.path] = true
				continue
			}
			readTotal += int(min(f.size+f.walSize, usageDBCopyMax)) // a big one is queried in place, not read whole
			// every query is past its last row: unchanged until the file changes again
			if done {
				next.Off[f.path], next.Mark[f.path] = f.size, usageMarker(f)
			}
			if err := add(f, rows); err != nil {
				return false, err
			}
			if done && f.src.Every > 0 {
				usageReadAt[f.path] = time.Now() // only once its rows are on their way: a failed push is retried next pass
			}
		default: // jsonl, markdown
			usageTailFirst(f, &next, recent)
			for next.Off[f.path] < f.size && readTotal < usageReadBudget && time.Now().Before(deadline) {
				off := next.Off[f.path]
				lines, to, raw, n, err := usageReadLines(f, off, 0, usagePushBytes-pendingBytes, spec.StringCap)
				if err != nil {
					unreadable[f.path] = true
					break
				}
				if to == off {
					break // only a partial line so far
				}
				readTotal += raw
				if len(lines) > 0 {
					lines = append(usageHeader(f, next.Line[f.path], sibs), lines...)
				}
				next.Off[f.path] = to
				next.Line[f.path] += n
				if err := add(f, lines); err != nil {
					return false, err
				}
				if to >= f.size {
					break
				}
			}
		}
	}
	// then the older parts recent-first skipped, newest file first and newest days first: only while a user asks for
	// days not read yet (want); the last day alone is read without asking
	for i := range files {
		f := &files[i]
		for g, ok := next.Gap[f.path]; ok && readTotal < usageReadBudget && time.Now().Before(deadline); g, ok = next.Gap[f.path] {
			if !g.wanted(want) {
				break
			}
			if g.At >= g.To { // start the next chunk back in time
				if g = usageNextChunk(f, g); g.To <= g.From {
					delete(next.Gap, f.path)
					break
				}
			}
			lines, to, raw, _, err := usageReadLines(f, g.At, g.To, usagePushBytes-pendingBytes, spec.StringCap)
			if err != nil {
				unreadable[f.path] = true
				break
			}
			readTotal += raw
			if to == g.At {
				to = g.To // a cut line at the chunk's end: nothing more to read in it
			}
			g.At = to
			if g.At >= g.To {
				g.To, g.At = g.Cs, g.Cs // chunk done: the unread part ends where it began
			}
			if g.To <= g.From {
				delete(next.Gap, f.path)
			} else {
				next.Gap[f.path] = g
			}
			if err := add(f, lines); err != nil {
				return false, err
			}
		}
	}
	if len(pending) > 0 || !pushed && len(files) > 0 { // the rest, or just the progress when nothing was new
		return more(), flush()
	}
	return more(), nil
}

// usageTailFirst: a recent-first file whose unread part starts before spec.Recent jumps to its first line from
// Recent on (found by the time in each line's RecentField); what it skips is read after the run's forward reads
// (state Gap). Lines are assumed to be written in time order, as session logs are.
// usageOlderByDate: a file not written since the recent window began holds nothing from it, so its unread part is
// older history at once (read only when a user asks for those days), without opening it. Every file is marked
// before reading starts, so "last day left" is only the last day's files from the first progress report on.
func usageOlderByDate(files []usageFile, st *usageState, recent time.Time) {
	if recent.IsZero() {
		return
	}
	for i := range files {
		f := &files[i]
		if !usageLineKind(f.src) || f.src.RecentField == "" || f.src.Header || f.src.Kind == "markdown" {
			continue
		}
		if !f.mtime.Before(recent) {
			continue
		}
		off := st.Off[f.path]
		if _, has := st.Gap[f.path]; has || off >= f.size {
			continue
		}
		st.Gap[f.path] = usageGap{From: off, Cs: f.size, At: f.size, To: f.size}
		st.Off[f.path] = f.size
	}
}

// usageDropKeys: st without the positions of the files of the given programs (they are read again from the start).
func usageDropKeys(st usageState, files []usageFile, keys []string) usageState {
	out := cloneState(st)
	for _, f := range files {
		if !aiHasStr(keys, f.src.Key) {
			continue
		}
		delete(out.Off, f.path)
		delete(out.Line, f.path)
		delete(out.Mark, f.path)
		delete(out.Gap, f.path)
		for k := range out.Cur {
			if strings.HasPrefix(k, f.path+"|") {
				delete(out.Cur, k)
			}
		}
	}
	return out
}

func usageTailFirst(f *usageFile, st *usageState, recent time.Time) {
	if f.src.RecentField == "" || recent.IsZero() || f.src.Header || f.src.Kind == "markdown" {
		return
	}
	off := st.Off[f.path]
	if _, has := st.Gap[f.path]; has || f.size-off < usageRecentMin {
		return
	}
	fh, err := usageOpen(f.path)
	if err != nil {
		return
	}
	defer fh.Close()
	start, ok := usageRecentStart(fh, off, f.size, f.src.RecentField, recent)
	if !ok || start-off < usageRecentMin {
		return
	}
	start = min(start, f.size) // nothing from the recent window: the whole unread part is older history
	st.Gap[f.path] = usageGap{From: off, Cs: start, At: start, To: start}
	st.Off[f.path] = start
}

const (
	usageRecentMin     = 1 << 20 // less unread than this: read the file in order
	usageBackfillChunk = 8 << 20 // the older part is filled back in time in steps of this size
)

// usageGap: the older part of a file recent-first skipped, [From, To) still unread except [At, To) of the current
// chunk [Cs, To) already read up to At. Ct: the time of the chunk's first line (how far back it has filled).
type usageGap struct {
	From int64  `json:"from"`
	Cs   int64  `json:"cs"`
	At   int64  `json:"at"`
	To   int64  `json:"to"`
	Ct   string `json:"ct,omitempty"`
}

func (g usageGap) unread() int64 { return (g.Cs - g.From) + (g.To - g.At) }

// wanted: a user waits for history back to want and this gap has not filled back that far yet (a chunk started
// is read to its end: its later lines may be inside the asked-for days).
func (g usageGap) wanted(want time.Time) bool {
	if want.IsZero() {
		return false
	}
	t, err := time.Parse(time.RFC3339Nano, g.Ct)
	return err != nil || !t.Before(want) || g.At < g.To
}

// usageNextChunk starts the next chunk back in time: the line start at or after max(From, To-chunk) up to To.
func usageNextChunk(f *usageFile, g usageGap) usageGap {
	pos := max(g.From, g.To-usageBackfillChunk)
	cs := g.From
	fh, err := usageOpen(f.path)
	if err != nil {
		return usageGap{From: g.From, Cs: g.From, At: g.From, To: g.To}
	}
	defer fh.Close()
	r := bufio.NewReaderSize(fh, 64<<10)
	if pos > g.From {
		if _, err := fh.Seek(pos, io.SeekStart); err == nil {
			if b, err := r.ReadBytes('\n'); err == nil && pos+int64(len(b)) < g.To {
				cs = pos + int64(len(b))
			}
		}
	}
	ct := ""
	if _, err := fh.Seek(cs, io.SeekStart); err == nil {
		r.Reset(fh)
		if b, err := r.ReadBytes('\n'); err == nil {
			var m map[string]json.RawMessage
			var v string
			if json.Unmarshal(b, &m) == nil && json.Unmarshal(m[f.src.RecentField], &v) == nil {
				ct = v
			}
		}
	}
	return usageGap{From: g.From, Cs: cs, At: cs, To: g.To, Ct: ct}
}

// usageRecentStart: the start of the first line at or after lo (a line start) whose time is at or after cutoff,
// within 64 KB (binary search on byte offsets).
func usageRecentStart(fh *os.File, lo, size int64, field string, cutoff time.Time) (int64, bool) {
	// at: the first line start at or after pos and the first time found from there (a few lines may carry none)
	at := func(pos int64) (int64, time.Time, bool) {
		if _, err := fh.Seek(pos, io.SeekStart); err != nil {
			return 0, time.Time{}, false
		}
		r := bufio.NewReaderSize(fh, 64<<10)
		if pos > lo {
			b, err := r.ReadBytes('\n')
			if err != nil {
				return size, time.Time{}, false
			}
			pos += int64(len(b))
		}
		first := pos
		for i := 0; i < 50; i++ {
			b, err := r.ReadBytes('\n')
			if err != nil {
				return first, time.Time{}, false
			}
			var m map[string]json.RawMessage
			var v string
			if json.Unmarshal(b, &m) == nil && json.Unmarshal(m[field], &v) == nil {
				if t, err := time.Parse(time.RFC3339Nano, v); err == nil {
					return first, t, true
				}
			}
		}
		return first, time.Time{}, false
	}
	if _, t, ok := at(lo); !ok || !t.Before(cutoff) {
		return lo, false // already recent from where it stands (or no times): nothing to skip
	}
	hi := size
	for hi-lo > 64<<10 {
		mid := lo + (hi-lo)/2
		if _, t, ok := at(mid); ok && t.Before(cutoff) {
			lo = mid
		} else {
			hi = mid
		}
	}
	// exact: from the line start at lo, the first line whose time is at or after cutoff (within ~64 KB)
	pos, _, _ := at(lo)
	if _, err := fh.Seek(pos, io.SeekStart); err != nil {
		return 0, false
	}
	r := bufio.NewReaderSize(fh, 64<<10)
	for pos < size {
		b, err := r.ReadBytes('\n')
		if err != nil {
			break
		}
		var m map[string]json.RawMessage
		var v string
		if json.Unmarshal(b, &m) == nil && json.Unmarshal(m[field], &v) == nil {
			if t, err := time.Parse(time.RFC3339Nano, v); err == nil && !t.Before(cutoff) {
				return pos, pos > 0
			}
		}
		pos += int64(len(b))
	}
	return pos, pos > 0
}

func usageLineKind(s *usageSource) bool {
	return s.Kind == "" || s.Kind == "jsonl" || s.Kind == "markdown"
}
