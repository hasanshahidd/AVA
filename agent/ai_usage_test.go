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
	lines, off, _, err := usageReadLines(f, 0, 1<<20, 512)
	if err != nil || len(lines) != 2 || off != int64(len("# aider chat started at 2026-12-12 10:00:00\n#### fix it\n")) {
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
	line, err := usageWhole(f, 512)
	if err != nil || line == nil || strings.Contains(string(line), "secret") {
		t.Fatalf("whole json: %s %v", line, err)
	}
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
	lines, off, _, err := usageReadLines(f, 0, 1<<20, 512)
	if err != nil || len(lines) != 1 {
		t.Fatalf("want 1 kept line, got %d (%v)", len(lines), err)
	}
	if want := int64(strings.LastIndex(body, "\n") + 1); off != want {
		t.Fatalf("offset %d, want %d (partial last line left for later)", off, want)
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
