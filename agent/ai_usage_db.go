package main

// AI usage from programs that keep their history in SQLite (Cursor, OpenCode, Goose, Ollama app, ...): the
// server's queries run on a private COPY of the database and its -wal (the program keeps writing the original),
// and only rows past each query's cursor are sent. Mirror of local_usage.sqlite_rows on the server, which runs
// the same queries for the agentless scan.

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	_ "modernc.org/sqlite"
)

var stateDirForTest string

const (
	usageDBCopyMax    = 64 << 20         // databases up to this size are read from a private copy
	usageQueryTimeout = 20 * time.Second // per query, on a database a user of the PC may have crafted
)

var usageCursorName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)
var usageSelect = regexp.MustCompile(`(?is)^\s*(select|with)\b`)

// usageSafeQuery: one read-only SELECT with a plain cursor column, so no second statement (ATTACH, PRAGMA) can ride
// along even if the spec was tampered with on the way. Mirror of local_usage.safe_query.
func usageSafeQuery(q usageQuery) bool {
	return !strings.Contains(q.Query, ";") && usageSelect.MatchString(q.Query) && usageCursorName.MatchString(q.Cursor)
}

func usageCopy(src, dst string, max int64) error {
	in, err := usageOpen(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	if n, err := io.Copy(out, io.LimitReader(in, max+1)); err != nil || n > max {
		out.Close()
		if err == nil {
			err = fmt.Errorf("%s grew past %d bytes while being copied", src, max)
		}
		return err
	}
	return out.Close()
}

// usageDBValue: a column value as the server's Python sees it (binary as "base64:...").
func usageDBValue(v any) any {
	switch x := v.(type) {
	case []byte:
		return "base64:" + base64.StdEncoding.EncodeToString(x)
	case time.Time: // only for bare DATE/DATETIME columns, which the server's queries avoid
		return x.Format("2006-01-02 15:04:05.999999999-07:00")
	}
	return v
}

// usageDBRows: the new rows of every query of f's source, shaped like lines, and whether every query is done
// (returned fewer rows than max_rows). Cursors in cur advance ("<file>|<query>").
func usageDBRows(f *usageFile, cur map[string]json.RawMessage, capN int) ([]json.RawMessage, bool, error) {
	base := stateDirForTest
	if base == "" {
		base = filepath.Dir(statePath()) // the agent's own data folder (admins only), never the program's
	}
	dir, err := os.MkdirTemp(base, "ai-usage-db-")
	if err != nil {
		return nil, false, err
	}
	defer os.RemoveAll(dir)
	dsn := filepath.Join(dir, "db.sqlite")
	if f.size+f.walSize <= usageDBCopyMax {
		if err := usageCopy(f.path, dsn, usageDBCopyMax); err != nil {
			return nil, false, err
		}
		if f.walSize > 0 {
			_ = usageCopy(f.path+"-wal", dsn+"-wal", usageDBCopyMax) // gone meanwhile (checkpointed): the copy is still consistent
		}
	} else {
		// too big to copy every few minutes (Cursor's can be GBs): read it where it is, read-only. Like any SQLite
		// reader this takes a shared read lock for the query only; in WAL mode the program keeps writing meanwhile.
		if li, err := os.Lstat(f.path); err != nil || !li.Mode().IsRegular() {
			return nil, false, fmt.Errorf("%s is not a regular file", f.path)
		}
		p := filepath.ToSlash(f.path)
		if !strings.HasPrefix(p, "/") {
			p = "/" + p // file:///C:/... on Windows
		}
		dsn = (&url.URL{Scheme: "file", Path: p, RawQuery: "mode=ro&_pragma=busy_timeout(2000)"}).String()
	}
	conn, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, false, err
	}
	defer conn.Close()
	conn.SetMaxOpenConns(1)
	for _, pragma := range []string{"PRAGMA query_only=1", "PRAGMA trusted_schema=OFF"} { // never writes; a planted view runs no functions
		if _, err := conn.Exec(pragma); err != nil {
			return nil, false, err
		}
	}
	maxRows := f.src.MaxRows
	if maxRows <= 0 {
		maxRows = 5000
	}
	var out []json.RawMessage
	done := true
	for qi, q := range f.src.Queries {
		if !usageSafeQuery(q) {
			continue
		}
		key := f.path + "|" + strconv.Itoa(qi)
		var start any = int64(math.MinInt64)
		if raw, ok := cur[key]; ok {
			dec := json.NewDecoder(bytes.NewReader(raw))
			dec.UseNumber()
			var v any
			if dec.Decode(&v) == nil {
				if n, ok := v.(json.Number); ok {
					if i, err := n.Int64(); err == nil {
						v = i
					} else if fl, err := n.Float64(); err == nil {
						v = fl
					}
				}
				start = v
			}
		}
		ctx, cancel := context.WithTimeout(context.Background(), usageQueryTimeout) // a crafted view cannot spin forever
		rows, err := conn.QueryContext(ctx, fmt.Sprintf(`SELECT * FROM (%s) WHERE "%s" > ? ORDER BY "%s" LIMIT ?`, q.Query, q.Cursor, q.Cursor),
			start, maxRows)
		if err != nil {
			cancel()
			continue // this schema version is covered by another query
		}
		cols, _ := rows.Columns()
		ci := -1
		for i, c := range cols {
			if c == q.Cursor {
				ci = i
			}
		}
		n := 0
		for rows.Next() {
			vals := make([]any, len(cols))
			ptrs := make([]any, len(cols))
			for i := range vals {
				ptrs[i] = &vals[i]
			}
			if rows.Scan(ptrs...) != nil {
				continue
			}
			m := make(map[string]any, len(cols)+1)
			for i, c := range cols {
				m[c] = usageDBValue(vals[i])
			}
			m["_q"] = qi
			n++
			if ci >= 0 {
				if b, err := json.Marshal(usageDBValue(vals[ci])); err == nil {
					cur[key] = b
				}
			}
			b, err := json.Marshal(usageSlim(m, f.src, capN, ""))
			if err == nil {
				out = append(out, b)
			}
		}
		rows.Close()
		cancel()
		if n >= maxRows {
			done = false
		}
	}
	return out, done, nil
}
