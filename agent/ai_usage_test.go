package main

import (
	"bufio"
	"database/sql"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"
)

func testSource() *usageSource {
	s := &usageSource{Key: "claude-code", Globs: map[string][]string{"linux": {"~/.claude/projects/*/*.jsonl"}},
		Keep: map[string][]string{"type": {"user", "assistant"}},
		Pick: []string{"type", "message.content", "message.usage.input_tokens"},
		Drop: []string{"message.content.*.signature"}, Caps: map[string]int{"message.content.*.input": 4}}
	s.dropOK = map[string]bool{"message.content.*.signature": true}
	return s
}

func TestUsageMatch(t *testing.T) {
	g := []string{"~/.claude/projects/*/*.jsonl"}
	if !usageMatch(".claude/projects/p/s.jsonl", g) || usageMatch(".claude/projects/p/x/s.jsonl", g) {
		t.Fatal("glob match wrong")
	}
	d := []string{"~/.kiro/sessions/**/messages.jsonl"}
	for _, ok := range []string{".kiro/sessions/messages.jsonl", ".kiro/sessions/a/b/messages.jsonl"} {
		if !usageMatch(ok, d) {
			t.Fatalf("** must match %s", ok)
		}
	}
	if usageMatch(".kiro/sessions/a/other.jsonl", d) {
		t.Fatal("** matched the wrong file")
	}
}

func TestUsageMarkdownLines(t *testing.T) {
	p := filepath.Join(t.TempDir(), ".aider.chat.history.md")
	_ = os.WriteFile(p, []byte("# aider chat started at 2026-12-12 10:00:00\n#### fix it\npartial"), 0o600)
	f := &usageFile{src: &usageSource{Key: "aider", Kind: "markdown"}, path: p}
	lines, off, _, nl, err := usageReadLines(f, 0, 0, 1<<20, 512)
	if err != nil || len(lines) != 2 || nl != 2 || off != int64(len("# aider chat started at 2026-12-12 10:00:00\n#### fix it\n")) {
		t.Fatalf("markdown: %v %d %v", lines, off, err)
	}
	if string(lines[1]) != `{"text":"#### fix it"}` {
		t.Fatalf("markdown line: %s", lines[1])
	}
}

func TestUsageWholeJSON(t *testing.T) {
	p := filepath.Join(t.TempDir(), "s.json")
	_ = os.WriteFile(p, []byte(`{"type":"user","message":{"content":"hi"},"secret":1}`), 0o600)
	src := testSource()
	src.Kind = "json"
	f := &usageFile{src: src, path: p, size: 60}
	lines, err := usageWhole(f, 512)
	if err != nil || len(lines) != 1 || strings.Contains(string(lines[0]), "secret") {
		t.Fatalf("whole json: %s %v", lines, err)
	}
	// a JSON array: one line per item; JSON lines (a change log): every line; a half-written file: nothing yet
	for body, want := range map[string]int{
		`[{"type":"user"},{"type":"assistant"},{"type":"other"}]`:   2,
		"{\"type\":\"user\"}\n{\"type\":\"assistant\"}\n{\"type\":": 2,
	} {
		_ = os.WriteFile(p, []byte(body), 0o600)
		f.size = int64(len(body))
		got, err := usageWhole(f, 512)
		if err != nil || len(got) != want {
			t.Fatalf("%q: %d lines, %v", body, len(got), err)
		}
	}
	_ = os.WriteFile(p, []byte(`{"type":`), 0o600)
	f.size = 8
	if got, err := usageWhole(f, 512); got != nil || err != nil {
		t.Fatalf("half-written file must wait: %v %v", got, err)
	}
	f.size = 60
	src.MaxBytes = 10
	if _, err := usageWhole(f, 512); err == nil {
		t.Fatal("a file over max_bytes must be refused")
	}
}

func TestUsageDBRows(t *testing.T) {
	dir := t.TempDir()
	stateDirForTest = dir
	p := filepath.Join(dir, "app.db")
	conn, err := sql.Open("sqlite", p)
	if err != nil {
		t.Fatal(err)
	}
	for _, q := range []string{"CREATE TABLE m (id INTEGER PRIMARY KEY, body TEXT, at DATETIME, pic BLOB)",
		"INSERT INTO m (body, at, pic) VALUES ('a', '2026-12-12 10:00:00', x'00ff'), ('b', '2026-12-12 10:01:00', NULL), ('c', '2026-12-12 10:02:00', NULL)"} {
		if _, err := conn.Exec(q); err != nil {
			t.Fatal(err)
		}
	}
	conn.Close()
	src := &usageSource{Key: "x", Kind: "sqlite", MaxRows: 2,
		Queries: []usageQuery{{Query: "SELECT id, body, CAST(at AS TEXT) AS at, pic FROM m", Cursor: "id"}}}
	f := &usageFile{src: src, path: p}
	cur := map[string]json.RawMessage{}
	rows, done, err := usageDBRows(f, cur, 512)
	if err != nil || len(rows) != 2 || done {
		t.Fatalf("first read: %d rows, done=%v, %v", len(rows), done, err)
	}
	if !strings.Contains(string(rows[0]), `"pic":"base64:AP8="`) || !strings.Contains(string(rows[0]), `"at":"2026-12-12 10:00:00"`) ||
		!strings.Contains(string(rows[0]), `"_q":0`) {
		t.Fatalf("row shape: %s", rows[0])
	}
	rows, done, err = usageDBRows(f, cur, 512)
	if err != nil || len(rows) != 1 || !done || !strings.Contains(string(rows[0]), `"body":"c"`) {
		t.Fatalf("second read must give only the new row: %d %v %v", len(rows), done, err)
	}
}

func TestUsageSlimPickDropCap(t *testing.T) {
	var m map[string]any
	_ = json.Unmarshal([]byte(`{"type":"assistant","secret":"x","message":{"usage":{"input_tokens":5,"other":1},
		"content":[{"type":"tool_use","input":"abcdefgh","signature":"zz"}]}}`), &m)
	s := testSource()
	if !usageKept(m, s) {
		t.Fatal("assistant line must be kept")
	}
	b, _ := json.Marshal(usageSlim(m, s, 512, ""))
	got := string(b)
	for _, bad := range []string{"secret", "signature", "other", "abcdefgh"} {
		if strings.Contains(got, bad) {
			t.Fatalf("%q must be gone: %s", bad, got)
		}
	}
	var nested map[string]any
	_ = json.Unmarshal([]byte(`{"type":"user","message":{"content":[{"input":{"file_path":"abcdefgh"}}]}}`), &nested)
	if b2, _ := json.Marshal(usageSlim(nested, s, 512, "")); !strings.Contains(string(b2), `"file_path":"abcd"`) {
		t.Fatalf("a cap must apply under its path: %s", b2)
	}
	if !strings.Contains(got, `"input":"abcd"`) || !strings.Contains(got, `"input_tokens":5`) {
		t.Fatalf("picked fields missing or not capped: %s", got)
	}
	if usageKept(map[string]any{"type": "system"}, s) {
		t.Fatal("system line must be dropped")
	}
}

func TestUsageCutUTF8(t *testing.T) {
	if got := usageCut("aé", 2); got != "a" {
		t.Fatalf("cut split a character: %q", got)
	}
}

func TestUsageReadLinesStopsAtPartialLine(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "s.jsonl")
	body := `{"type":"user","message":{"content":"hi"}}` + "\n" + `{"type":"system"}` + "\n" + `{"type":"assistant"`
	_ = os.WriteFile(p, []byte(body), 0o600)
	f := &usageFile{src: testSource(), path: p, size: int64(len(body))}
	lines, off, _, nl, err := usageReadLines(f, 0, 0, 1<<20, 512)
	if err != nil || len(lines) != 1 {
		t.Fatalf("want 1 kept line, got %d (%v)", len(lines), err)
	}
	if want := int64(strings.LastIndex(body, "\n") + 1); off != want || nl != 2 {
		t.Fatalf("offset %d, want %d, lines %d (partial last line left for later; skipped lines still counted)", off, want, nl)
	}
}

func TestUsageLineSkipsHugeLine(t *testing.T) {
	big := strings.Repeat("x", usageMaxLine+10) + "\n" + "{}\n"
	r := bufio.NewReaderSize(strings.NewReader(big), 4096)
	_, n, skipped, err := usageLine(r)
	if err != nil || !skipped || n != usageMaxLine+11 {
		t.Fatalf("huge line: n=%d skipped=%v err=%v", n, skipped, err)
	}
	line, _, skipped, _ := usageLine(r)
	if skipped || string(line) != "{}" {
		t.Fatalf("next line wrong: %q", line)
	}
}

func TestUsageGlobFollowsThePatternOnly(t *testing.T) {
	home := t.TempDir()
	for _, p := range []string{".claude/projects/p/s 1.jsonl", ".claude/projects/p/x.txt", ".claude/projects/p/deep/s.jsonl",
		".lmstudio/conversations/a/b/z.conversation.json", "proj/.aider.chat.history.md"} {
		_ = os.MkdirAll(filepath.Join(home, filepath.Dir(p)), 0o700)
		_ = os.WriteFile(filepath.Join(home, p), []byte("{}\n"), 0o600)
	}
	_ = os.Symlink(filepath.Join(home, ".claude"), filepath.Join(home, "linked")) // never followed
	for glob, want := range map[string]int{
		".claude/projects/*/*.jsonl":                     1,
		".lmstudio/conversations/**/*.conversation.json": 1,
		"*/.aider.chat.history.md":                       1,
		"linked/projects/*/*.jsonl":                      0,
	} {
		var got []string
		usageGlob(home, strings.Split(glob, "/"), &got)
		if len(got) != want {
			t.Fatalf("%s: %v", glob, got)
		}
	}
}

func TestUsageHeaderCarriesLineTimeAndSiblings(t *testing.T) {
	dir := t.TempDir()
	_ = os.MkdirAll(filepath.Join(dir, "ws", "chatSessions"), 0o700)
	_ = os.WriteFile(filepath.Join(dir, "ws", "workspace.json"), []byte(`{"folder":"file:///c%3A/proj"}`), 0o600)
	p := filepath.Join(dir, "ws", "chatSessions", "s.jsonl")
	_ = os.WriteFile(p, []byte("{}\n"), 0o600)
	f := &usageFile{src: &usageSource{Header: true, Siblings: []string{"../workspace.json", "missing.json", "../../../../etc/x.json", "/etc/x.json"}}, path: p}
	h := usageHeader(f, 7, map[string]map[string]any{})
	if len(h) != 1 || !strings.Contains(string(h[0]), `"line":7`) || !strings.Contains(string(h[0]), `"../workspace.json":{"folder":"file:///c%3A/proj"}`) ||
		strings.Contains(string(h[0]), "missing") {
		t.Fatalf("header: %s", h)
	}
	if usageHeader(&usageFile{src: &usageSource{}, path: p}, 0, map[string]map[string]any{}) != nil {
		t.Fatal("no header unless the source asks")
	}
}

func TestAiPasswdHomesAndDomainFolders(t *testing.T) {
	dir := t.TempDir()
	pw := filepath.Join(dir, "passwd")
	_ = os.WriteFile(pw, []byte("root:x:0:0::/root:/bin/sh\nsvc:x:998:998::/var/lib/svc:/bin/false\n"+
		"alice:x:1000:1000::/srv/home/alice:/bin/bash\nnobody:x:65534:65534::/nonexistent:/bin/false\nbad line\n"), 0o600)
	if got := aiPasswdHomes(pw); len(got) != 1 || got[0] != "/srv/home/alice" {
		t.Fatalf("passwd homes: %v", got)
	}
	corp := filepath.Join(dir, "CORP")
	_ = os.MkdirAll(filepath.Join(corp, "bob"), 0o700)
	_ = os.MkdirAll(filepath.Join(dir, "carol", ".config"), 0o700)
	if !aiOnlyFolders(corp) || aiOnlyFolders(filepath.Join(dir, "carol")) {
		t.Fatal("a domain folder holds only folders; a home has dot files")
	}
}

func TestUsageRecentFirstJumpsToTheLastDaysThenFillsTheRest(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "s.jsonl")
	day0 := time.Date(2026, 12, 1, 0, 0, 0, 0, time.UTC)
	var b strings.Builder
	pad := strings.Repeat("x", 400)
	for i := 0; i < 10*1000; i++ { // 10 days, 1000 lines a day, ~4.5 MB
		ts := day0.Add(time.Duration(i) * 24 * time.Hour / 1000).Format(time.RFC3339Nano)
		fmt.Fprintf(&b, `{"type":"user","timestamp":%q,"n":%d,"pad":%q}`+"\n", ts, i, pad)
	}
	if err := os.WriteFile(p, []byte(b.String()), 0o600); err != nil {
		t.Fatal(err)
	}
	fi, _ := os.Stat(p)
	src := &usageSource{Key: "claude-code", Kind: "jsonl", RecentField: "timestamp"}
	f := &usageFile{src: src, path: p, size: fi.Size()}
	st := usageState{Off: map[string]int64{}, Line: map[string]int64{}, Gap: map[string]usageGap{}}
	cutoff := day0.Add(8 * 24 * time.Hour)
	usageTailFirst(f, &st, cutoff)
	g, ok := st.Gap[p]
	if !ok || g.From != 0 || g.To != st.Off[p] || g.At != g.To {
		t.Fatalf("gap %+v off %d", g, st.Off[p])
	}
	first, _, _, _, err := usageReadLines(f, st.Off[p], 0, 1<<20, 512)
	if err != nil || len(first) == 0 {
		t.Fatal(err)
	}
	var m map[string]any
	_ = json.Unmarshal(first[0], &m)
	ts, _ := time.Parse(time.RFC3339Nano, m["timestamp"].(string))
	if ts.Before(cutoff) || ts.After(cutoff.Add(5*time.Minute)) {
		t.Fatalf("first recent line at %v, want just after %v", ts, cutoff)
	}
	// already recent from where it stands: no jump
	st2 := usageState{Off: map[string]int64{p: g.To}, Line: map[string]int64{}, Gap: map[string]usageGap{}}
	usageTailFirst(f, &st2, cutoff)
	if _, ok := st2.Gap[p]; ok || st2.Off[p] != g.To {
		t.Fatalf("jumped again: %v", st2.Gap)
	}
	// progress counts the skipped part as not read
	pr := usageProgress([]usageFile{*f}, st.Off, st.Gap, map[string]bool{}, time.Time{})
	if pr["claude-code"]["done"] != 0 {
		t.Fatalf("progress %v", pr)
	}
	// the older part fills back in time: newest chunk first, every line once, ending at the file start
	seen := map[float64]bool{}
	prevFirst := 1e18
	for steps := 0; ; steps++ {
		if steps > 100 {
			t.Fatal("backfill does not end")
		}
		if g.At >= g.To {
			if g = usageNextChunk(f, g); g.To <= g.From {
				break
			}
		}
		lines, to, _, _, err := usageReadLines(f, g.At, g.To, 1<<30, 512)
		if err != nil || to != g.To {
			t.Fatalf("chunk read to %d want %d (%v)", to, g.To, err)
		}
		var firstN float64 = -1
		for _, l := range lines {
			var x map[string]any
			_ = json.Unmarshal(l, &x)
			v := x["n"].(float64)
			if seen[v] {
				t.Fatalf("line %v read twice", v)
			}
			seen[v] = true
			if firstN < 0 {
				firstN = v
			}
		}
		if firstN >= prevFirst {
			t.Fatalf("chunk starting at line %v is not older than the previous (%v)", firstN, prevFirst)
		}
		prevFirst = firstN
		g.At = to
		g.To, g.At = g.Cs, g.Cs
		if g.To <= g.From {
			break
		}
	}
	recentN := 8 * 1000 // lines before the cutoff
	if len(seen) != recentN {
		t.Fatalf("backfill read %d lines, want %d", len(seen), recentN)
	}
	// a user waiting for older days: wanted until the chunk start is older than the wish
	w := day0.Add(5 * 24 * time.Hour)
	if !(usageGap{Ct: day0.Add(6 * 24 * time.Hour).Format(time.RFC3339Nano)}).wanted(w) ||
		(usageGap{Ct: day0.Add(4 * 24 * time.Hour).Format(time.RFC3339Nano)}).wanted(w) || (usageGap{}).wanted(time.Time{}) {
		t.Fatal("wanted")
	}
}

func TestUsageWholeFilesComeBeforeSessionLogs(t *testing.T) {
	line, db := &usageSource{Kind: "jsonl"}, &usageSource{Kind: "sqlite"}
	files := []usageFile{{src: line, path: "new.jsonl"}, {src: line, path: "old.jsonl"}, {src: db, path: "chat.db"}}
	sort.SliceStable(files, func(i, j int) bool { return !usageLineKind(files[i].src) && usageLineKind(files[j].src) })
	if files[0].path != "chat.db" || files[1].path != "new.jsonl" || files[2].path != "old.jsonl" {
		t.Fatalf("order %v %v %v", files[0].path, files[1].path, files[2].path)
	}
}

func TestUsageAFileWithNothingRecentIsAllOlderHistory(t *testing.T) {
	p := filepath.Join(t.TempDir(), "old.jsonl")
	day0 := time.Date(2026, 11, 1, 0, 0, 0, 0, time.UTC)
	var b strings.Builder
	for i := 0; i < 5000; i++ {
		fmt.Fprintf(&b, `{"type":"user","timestamp":%q,"pad":%q}`+"\n", day0.Add(time.Duration(i)*time.Minute).Format(time.RFC3339Nano), strings.Repeat("x", 400))
	}
	if err := os.WriteFile(p, []byte(b.String()), 0o600); err != nil {
		t.Fatal(err)
	}
	fi, _ := os.Stat(p)
	f := &usageFile{src: &usageSource{Key: "claude-code", Kind: "jsonl", RecentField: "timestamp"}, path: p, size: fi.Size()}
	st := usageState{Off: map[string]int64{}, Line: map[string]int64{}, Gap: map[string]usageGap{}}
	usageTailFirst(f, &st, day0.Add(30*24*time.Hour))
	if g, ok := st.Gap[p]; !ok || st.Off[p] != f.size || g.From != 0 || g.To != f.size {
		t.Fatalf("off %d gap %+v size %d", st.Off[p], st.Gap[p], f.size)
	}
	pr := usageProgress([]usageFile{*f}, st.Off, st.Gap, map[string]bool{}, time.Time{})["claude-code"]
	if pr["ahead"] != 0 || pr["done"] != 0 || pr["total"] != f.size {
		t.Fatalf("progress %v", pr)
	}
}

func TestUsageOlderDaysOnlyWhenAskedAndTheAskedRangeIsMeasured(t *testing.T) {
	want := time.Date(2026, 12, 6, 0, 0, 0, 0, time.UTC)
	g := usageGap{From: 0, Cs: 800, At: 800, To: 800, Ct: "2026-12-07T00:00:00Z"}
	if g.wanted(time.Time{}) {
		t.Fatal("nobody asked: no older days")
	}
	if !g.wanted(want) {
		t.Fatal("asked back past the gap's newest read day: keep filling")
	}
	old := usageGap{From: 0, Cs: 300, At: 300, To: 300, Ct: "2026-12-01T00:00:00Z"}
	if old.wanted(want) {
		t.Fatal("filled back past the asked day: stop")
	}
	if !(usageGap{From: 0, Cs: 300, At: 400, To: 500, Ct: "2026-12-01T00:00:00Z"}).wanted(want) {
		t.Fatal("a started chunk is read to its end")
	}
	src := &usageSource{Key: "claude-code"}
	files := []usageFile{
		{src: src, path: "new", size: 1000, mtime: want.Add(48 * time.Hour)},
		{src: src, path: "older", size: 500, mtime: want.Add(-time.Hour)},
	}
	pr := usageProgress(files, map[string]int64{"new": 1000, "older": 0}, map[string]usageGap{"new": g}, map[string]bool{}, want)["claude-code"]
	if pr["range"] != 1000 || pr["range_left"] != 800 || pr["ahead"] != 500 {
		t.Fatalf("progress %v", pr)
	}
}

func TestUsageFilesNotWrittenInTheLastDayAreOlderHistoryWithoutOpeningThem(t *testing.T) {
	recent := time.Date(2026, 12, 12, 0, 0, 0, 0, time.UTC)
	src := &usageSource{Key: "claude-code", Kind: "jsonl", RecentField: "timestamp"}
	files := []usageFile{
		{src: src, path: "/missing/today.jsonl", size: 1000, mtime: recent.Add(time.Hour)},
		{src: src, path: "/missing/old.jsonl", size: 4 << 30, mtime: recent.Add(-48 * time.Hour)},
		{src: src, path: "/missing/old-half-read.jsonl", size: 900, mtime: recent.Add(-time.Hour)},
	}
	st := usageState{Off: map[string]int64{"/missing/old-half-read.jsonl": 300}, Line: map[string]int64{}, Gap: map[string]usageGap{}}
	usageOlderByDate(files, &st, recent) // the paths do not exist: nothing may be opened
	if _, ok := st.Gap["/missing/today.jsonl"]; ok || st.Off["/missing/today.jsonl"] != 0 {
		t.Fatal("a file written today is read as usual")
	}
	if g := st.Gap["/missing/old.jsonl"]; st.Off["/missing/old.jsonl"] != 4<<30 || g.unread() != 4<<30 {
		t.Fatalf("old file: off %d gap %+v", st.Off["/missing/old.jsonl"], g)
	}
	if g := st.Gap["/missing/old-half-read.jsonl"]; g.From != 300 || g.unread() != 600 {
		t.Fatalf("half read: gap %+v", g)
	}
	pr := usageProgress(files, st.Off, st.Gap, map[string]bool{}, time.Time{})["claude-code"]
	if pr["ahead"] != 1000 { // only today's file is "last day left"
		t.Fatalf("ahead %d", pr["ahead"])
	}
}

func TestUsageDropKeysForgetsOnlyThatProgramsFiles(t *testing.T) {
	cc, cx := &usageSource{Key: "claude-code"}, &usageSource{Key: "codex"}
	files := []usageFile{{src: cc, path: "/a.jsonl"}, {src: cx, path: "/b.jsonl"}}
	st := usageState{Off: map[string]int64{"/a.jsonl": 5, "/b.jsonl": 7}, Line: map[string]int64{"/a.jsonl": 1},
		Mark: map[string]string{}, Cur: map[string]json.RawMessage{"/a.jsonl|q": json.RawMessage(`1`)},
		Gap: map[string]usageGap{"/a.jsonl": {From: 0, Cs: 5, At: 5, To: 5}}}
	out := usageDropKeys(st, files, []string{"claude-code"})
	if _, ok := out.Off["/a.jsonl"]; ok || len(out.Gap) != 0 || len(out.Cur) != 0 || out.Off["/b.jsonl"] != 7 {
		t.Fatalf("%+v", out)
	}
	if st.Off["/a.jsonl"] != 5 {
		t.Fatal("the original state is not changed")
	}
}
