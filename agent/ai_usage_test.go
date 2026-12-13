package main

import (
	"bufio"
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
	lines, off, _, nl, err := usageReadLines(f, 0, 1<<20, 512)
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
	lines, off, _, nl, err := usageReadLines(f, 0, 1<<20, 512)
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
