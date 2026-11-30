// Package collectors holds one read-only collector per software type (PostgreSQL,
// MySQL/MariaDB, SQL Server, Apache httpd, Nginx, IIS). The software agent
// (../swagent) is built once per profile ("-X main.profile=postgresql") and runs
// exactly one collector. Adding a software type = one new file that calls
// register() in init(), plus one row in the backend library.
//
// Every collector is READ-ONLY: it reads config files, runs version/config dump
// commands, and (databases) runs SELECT-only queries through the product's own
// local client with local OS auth (peer / Windows auth) or an optional local-only
// login file that is never sent to CAIVA.
package collectors

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"time"
)

// Config is the optional LOCAL login/override file (local.json next to the agent
// state). It never leaves the machine: the agent reads it to reach the local
// product and only reports the facts it collected.
type Config struct {
	Host     string `json:"host"`
	Port     int    `json:"port"`
	User     string `json:"user"`
	Password string `json:"password"`
	Database string `json:"database"`
	Instance string `json:"instance"` // SQL Server named instance
	Binary   string `json:"binary"`   // override path to the client / server binary
	Conf     string `json:"config"`   // override path to the main config file
}

// Report is what a collector found. Props follows the backend platform_properties
// contract: flat scalars plus named sections {status, data, note?}.
type Report struct {
	Product     string         `json:"product"`
	Version     string         `json:"version"`
	Edition     string         `json:"edition,omitempty"`
	Ports       []int          `json:"ports"`
	ConfigPaths []string       `json:"config_paths"`
	Props       map[string]any `json:"properties"`
}

// Collector is one software type. Query is nil for non-database software.
type Collector struct {
	Key     string // library key, e.g. "postgresql"
	Name    string // display name
	Kind    string // "database" | "webserver"
	OS      []string
	Collect func(c Config) (*Report, error)
	Query   func(c Config, sql string) ([][]string, error)
}

var registry = map[string]*Collector{}

func register(c *Collector) { registry[c.Key] = c }

// Get returns the collector for a profile key, or nil.
func Get(key string) *Collector { return registry[key] }

// Keys lists every registered profile (sorted).
func Keys() []string {
	out := make([]string, 0, len(registry))
	for k := range registry {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// ── read-only SQL guard (mirrors backend extended_runners._is_sql_readonly) ──────
var sqlDeny = regexp.MustCompile(`(?i)\b(INSERT|UPDATE|DELETE|TRUNCATE|DROP|ALTER|CREATE|GRANT|REVOKE|` +
	`EXEC|EXECUTE|MERGE|REPLACE|RENAME|COMMENT|RESET|RESTORE|BACKUP|` +
	`LOAD|HANDLER|CALL|PREPARE|DEALLOCATE|SET\s+\w+\s*=)\b`)

// sqlSet also catches "SET x = 1" (the trailing word boundary above needs a word char after "=").
var sqlSet = regexp.MustCompile(`(?i)(^|[^\w])SET\s+@{0,2}[\w.]+\s*=`)

// ReadOnlySQL reports whether sql is a single read-only statement. The server
// applies the same filter before it ships a query; this is the agent's own gate.
func ReadOnlySQL(sql string) error {
	s := strings.TrimSpace(sql)
	if s == "" {
		return errors.New("empty SQL")
	}
	if m := sqlDeny.FindString(s); m != "" {
		return errors.New("SQL rejected by read-only filter (" + m + ")")
	}
	if m := sqlSet.FindString(s); m != "" {
		return errors.New("SQL rejected by read-only filter (" + m + ")")
	}
	if strings.Contains(strings.TrimRight(strings.TrimRight(s, " \t\r\n;"), " \t\r\n"), ";") {
		return errors.New("multi-statement SQL not allowed")
	}
	return nil
}

// ── section helpers (backend platform_collectors/status.py contract) ─────────────
var deniedHints = []string{"permission denied", "access denied", "access is denied", "not authorized",
	"must be superuser", "must be a member", "insufficient priv", "privilege", "login failed",
	"password authentication failed", "no local login", "authentication failed"}
var unsupportedHints = []string{"not supported", "does not exist", "unrecognized", "unknown command",
	"command not found", "not recognized", "no such", "executable file not found"}

func classify(err error) string {
	m := strings.ToLower(err.Error())
	for _, h := range deniedHints {
		if strings.Contains(m, h) {
			return "permission_denied"
		}
	}
	for _, h := range unsupportedHints {
		if strings.Contains(m, h) {
			return "not_supported"
		}
	}
	return "error"
}

// Section wraps one collected block: discovered data, or the failure with its kind.
func Section(data any, err error) map[string]any {
	if err != nil {
		note := err.Error()
		if len(note) > 300 {
			note = note[:300]
		}
		return map[string]any{"status": classify(err), "data": nil, "note": note}
	}
	return map[string]any{"status": "discovered", "data": data}
}

// ── process helpers ──────────────────────────────────────────────────────────────

// Exec runs a command with a timeout and extra env; returns trimmed stdout, or an
// error carrying stderr. Never a shell: arguments are passed as-is.
func Exec(timeout time.Duration, env []string, name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	if len(env) > 0 {
		cmd.Env = append(os.Environ(), env...)
	}
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	cmd.Stdin = nil
	err := cmd.Run()
	if err != nil {
		msg := strings.TrimSpace(errb.String())
		if msg == "" {
			msg = err.Error()
		}
		return strings.TrimSpace(out.String()), errors.New(msg)
	}
	return strings.TrimSpace(out.String()), nil
}

// Combined runs a command and returns stdout+stderr (some tools, e.g. `nginx -v`,
// print their version on stderr). Error only when the program could not run.
func Combined(timeout time.Duration, name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	var b bytes.Buffer
	cmd.Stdout = &b
	cmd.Stderr = &b
	err := cmd.Run()
	if err != nil {
		var ee *exec.ExitError
		if !errors.As(err, &ee) {
			return "", err
		}
	}
	return strings.TrimSpace(b.String()), nil
}

// PowerShell runs a script with -NoProfile and returns stdout. Env carries values
// (SQL text, connection strings) so nothing is spliced into the script source.
//
// The script goes through a temp .ps1 (UTF-8 with BOM) run with -File, never
// -Command: Windows PowerShell 5.1 re-parses a -Command argument and mangles
// embedded quotes, and stdout is forced to UTF-8 so non-ASCII names survive.
func PowerShell(timeout time.Duration, env []string, script string) (string, error) {
	f, err := os.CreateTemp("", "caiva-*.ps1")
	if err != nil {
		return "", err
	}
	defer os.Remove(f.Name())
	_, werr := f.WriteString("\ufeff[Console]::OutputEncoding=[Text.Encoding]::UTF8\n" + script)
	f.Close()
	if werr != nil {
		return "", werr
	}
	return Exec(timeout, env, "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", f.Name())
}

// FirstExisting returns the first path that exists.
func FirstExisting(paths ...string) string {
	for _, p := range paths {
		if p == "" {
			continue
		}
		if st, err := os.Stat(p); err == nil && !st.IsDir() {
			return p
		}
	}
	return ""
}

// Which finds a program on PATH, else the first existing candidate path.
func Which(name string, candidates ...string) string {
	if p, err := exec.LookPath(name); err == nil {
		return p
	}
	return FirstExisting(candidates...)
}

// ReadSmall reads a text file up to 4 MB.
func ReadSmall(p string) (string, error) {
	f, err := os.Open(p)
	if err != nil {
		return "", err
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, 4<<20))
	return string(b), err
}

// ListeningPorts returns the TCP ports a process whose name contains one of
// procNames listens on (best-effort; empty when the OS tool is missing).
func ListeningPorts(procNames ...string) []int {
	seen := map[int]bool{}
	var ports []int
	add := func(p int) {
		if p > 0 && !seen[p] {
			seen[p] = true
			ports = append(ports, p)
		}
	}
	if runtime.GOOS == "windows" {
		names := make([]string, 0, len(procNames))
		for _, n := range procNames {
			names = append(names, "'"+strings.ReplaceAll(n, "'", "")+"'")
		}
		out, _ := PowerShell(30*time.Second, nil,
			"$n=@("+strings.Join(names, ",")+"); Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "+
				"ForEach-Object { $p=(Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName; "+
				"foreach($x in $n){ if($p -and $p -like \"*$x*\"){ $_.LocalPort } } }")
		for _, l := range strings.Fields(out) {
			add(atoi(l))
		}
		sort.Ints(ports)
		return ports
	}
	out, _ := Exec(15*time.Second, nil, "ss", "-ltnpH")
	if out == "" {
		out, _ = Exec(15*time.Second, nil, "netstat", "-ltnp")
	}
	for _, line := range strings.Split(out, "\n") {
		match := false
		for _, n := range procNames {
			if strings.Contains(line, n) {
				match = true
			}
		}
		if !match {
			continue
		}
		for _, f := range strings.Fields(line) {
			if i := strings.LastIndex(f, ":"); i >= 0 && strings.ContainsAny(f[:i], ".*:]") {
				add(atoi(f[i+1:]))
				break
			}
		}
	}
	sort.Ints(ports)
	return ports
}

func atoi(s string) int {
	n := 0
	for _, c := range strings.TrimSpace(s) {
		if c < '0' || c > '9' {
			return 0
		}
		n = n*10 + int(c-'0')
	}
	return n
}

var verRe = regexp.MustCompile(`(\d+\.\d+(?:\.\d+)*)`)

// FirstVersion pulls the first dotted version number out of s ("" when none).
func FirstVersion(s string) string { return verRe.FindString(s) }

// JSONRows decodes a JSON array of arrays (what the PowerShell helpers print).
func JSONRows(s string) ([][]string, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil, nil
	}
	var raw []json.RawMessage
	if err := json.Unmarshal([]byte(s), &raw); err != nil {
		// PowerShell collapses a one-element array to the element itself.
		raw = []json.RawMessage{json.RawMessage(s)}
	}
	var rows [][]string
	for _, r := range raw {
		var cells []any
		if err := json.Unmarshal(r, &cells); err != nil {
			var one any
			if json.Unmarshal(r, &one) != nil {
				return nil, err
			}
			cells = []any{one}
		}
		row := make([]string, len(cells))
		for i, c := range cells {
			row[i] = cellString(c)
		}
		rows = append(rows, row)
	}
	return rows, nil
}

func cellString(c any) string {
	switch v := c.(type) {
	case nil:
		return ""
	case string:
		return v
	case bool:
		if v {
			return "True"
		}
		return "False"
	case float64:
		b, _ := json.Marshal(v)
		return string(b)
	default:
		b, _ := json.Marshal(v)
		return string(b)
	}
}

// KV turns 2-column rows into a map (name → value).
func KV(rows [][]string) map[string]string {
	m := map[string]string{}
	for _, r := range rows {
		if len(r) >= 2 {
			m[r[0]] = r[1]
		}
	}
	return m
}

// Records turns rows into objects using the given column names.
func Records(rows [][]string, cols ...string) []map[string]any {
	out := make([]map[string]any, 0, len(rows))
	for _, r := range rows {
		m := map[string]any{}
		for i, c := range cols {
			if i < len(r) {
				m[c] = r[i]
			}
		}
		out = append(out, m)
	}
	return out
}
