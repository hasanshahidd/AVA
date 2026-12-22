package main

import (
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// The server's browser-history queries (testdata, written by backend tests/test_ai_browser_history.py) run here
// unchanged: only AI sites come back, as visit id + host + day (+ url only in the "full" query).
func TestUsageBrowserHistoryQueries(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("testdata", "browser_history_queries.json"))
	if err != nil {
		t.Fatal(err)
	}
	var qs map[string]map[string]string
	if err := json.Unmarshal(b, &qs); err != nil {
		t.Fatal(err)
	}
	now := time.Now().Unix()
	old := now - 200*86400
	schemas := map[string][]string{
		"chromium": {"CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT)",
			"CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)"},
		"firefox": {"CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT, title TEXT)",
			"CREATE TABLE moz_historyvisits (id INTEGER PRIMARY KEY, place_id INTEGER, visit_date INTEGER)"},
		"safari": {"CREATE TABLE history_items (id INTEGER PRIMARY KEY, url TEXT)",
			"CREATE TABLE history_visits (id INTEGER PRIMARY KEY, history_item INTEGER, visit_time REAL)"},
	}
	visit := map[string]func(int64) string{ // a unix time in the file's own unit
		"chromium": func(s int64) string { return strconvI((s + 11644473600) * 1000000) },
		"firefox":  func(s int64) string { return strconvI(s * 1000000) },
		"safari":   func(s int64) string { return strconvI(s - 978307200) },
	}
	table := map[string][2]string{"chromium": {"urls", "visits (url, visit_time)"},
		"firefox": {"moz_places", "moz_historyvisits (place_id, visit_date)"},
		"safari":  {"history_items", "history_visits (history_item, visit_time)"}}
	for kind, schema := range schemas {
		dir := t.TempDir()
		stateDirForTest = dir
		p := filepath.Join(dir, "History")
		conn, err := sql.Open("sqlite", p)
		if err != nil {
			t.Fatal(err)
		}
		stmts := append([]string{}, schema...)
		urls := []string{"https://chatgpt.com/c/secret-chat", "https://mybank.example/statement", "https://evilchatgpt.com/",
			"https://www.perplexity.ai/search?q=x", "file:///C:/chatgpt.com/x",
			"https://evil.example?x=.chatgpt.com", "https://chatgpt.com.evil.example/", "https://me@evil.example#.claude.ai"}
		for i, u := range urls {
			stmts = append(stmts, "INSERT INTO "+table[kind][0]+" (id, url) VALUES ("+strconvI(int64(i+1))+", '"+u+"')")
			stmts = append(stmts, "INSERT INTO "+table[kind][1]+" VALUES ("+strconvI(int64(i+1))+", "+visit[kind](now-3600)+")")
		}
		stmts = append(stmts, "INSERT INTO "+table[kind][1]+" VALUES (1, "+visit[kind](old)+")") // older than 90 days
		for _, q := range stmts {
			if _, err := conn.Exec(q); err != nil {
				t.Fatalf("%s: %s: %v", kind, q, err)
			}
		}
		conn.Close()
		for _, mode := range []string{"short", "full"} {
			src := &usageSource{Key: "browser-x", Kind: "sqlite", Queries: []usageQuery{{Query: qs[kind][mode], Cursor: "cur"}}}
			rows, done, err := usageDBRows(&usageFile{src: src, path: p}, map[string]json.RawMessage{}, 512)
			if err != nil || !done {
				t.Fatalf("%s %s: %v", kind, mode, err)
			}
			var hosts []string
			for _, r := range rows {
				s := string(r)
				if strings.Contains(s, "mybank") || strings.Contains(s, "evil") || strings.Contains(s, "file:") {
					t.Fatalf("%s %s: non-AI history sent: %s", kind, mode, s)
				}
				if (mode == "short") == strings.Contains(s, `"url"`) {
					t.Fatalf("%s %s: url must be sent only by the full query: %s", kind, mode, s)
				}
				var m map[string]any
				_ = json.Unmarshal(r, &m)
				if m["day"] != time.Unix(now-3600, 0).UTC().Format("2006-01-02") {
					t.Fatalf("%s %s: day %v", kind, mode, m["day"])
				}
				hosts = append(hosts, m["host"].(string))
			}
			if strings.Join(hosts, ",") != "chatgpt.com,www.perplexity.ai" {
				t.Fatalf("%s %s: hosts %v", kind, mode, hosts)
			}
		}
	}
}

func TestUsageTooSoon(t *testing.T) {
	f := &usageFile{src: &usageSource{Every: 900}, path: "h"}
	now := time.Now()
	if usageTooSoon(f, now) {
		t.Fatal("never read: read now")
	}
	usageReadAt["h"] = now.Add(-time.Minute)
	if !usageTooSoon(f, now) {
		t.Fatal("read a minute ago: wait")
	}
	usageReadAt["h"] = now.Add(-16 * time.Minute)
	if usageTooSoon(f, now) {
		t.Fatal("read 16 minutes ago: read again")
	}
	if usageTooSoon(&usageFile{src: &usageSource{}, path: "h"}, now) {
		t.Fatal("a source without every is never held back")
	}
	delete(usageReadAt, "h")
}

func strconvI(n int64) string { return strconv.FormatInt(n, 10) }
