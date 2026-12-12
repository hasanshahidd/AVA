package main

import (
	"bufio"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func testSource() *usageSource {
	s := &usageSource{Key: "claude-code", Globs: []string{"~/.claude/projects/*/*.jsonl"},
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
