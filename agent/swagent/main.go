// CAIVA software agent: one binary per software type, built from this one
// codebase with a baked profile:
//
//	go build -ldflags "-s -w -X main.profile=postgresql" -o ava-swagent-postgresql ./swagent
//
// It runs on the machine where the software lives, identifies the instance
// (version, edition, ports, config paths), collects the software's own security
// facts READ-ONLY, and runs that software's CIS rules locally when CAIVA asks.
// Same enrollment / heartbeat / token model as the OS agent; the backend binds it
// to the software's own (child) asset.
//
// Config the installer writes (config.json next to the state): URL, Tenant,
// Enroll, Proxy. Optional operator file local.json (DB login / path overrides)
// is read locally and NEVER sent to CAIVA. AVA_ONCE=1 = one pass then exit.
package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"avaagent/collectors"
)

// profile is baked at build time (-X main.profile=<key>). AVA_PROFILE overrides
// it only when the build left it empty (development runs).
var profile = ""

// appKey is the product the generic application agent (profile "app") watches,
// from "--app <key>" on its command line (the installer puts it in the service).
var appKey = ""

// agentKey names this install: the software profile, or the app for the app agent.
func agentKey() string {
	if profile == "app" {
		return appKey
	}
	return profile
}

const swVersion = "1.0.1"

func stateDir() string {
	if runtime.GOOS == "windows" {
		base := os.Getenv("ProgramData")
		if base == "" {
			base = `C:\ProgramData`
		}
		return filepath.Join(base, "AvaAgent-"+agentKey())
	}
	return "/etc/ava-agent-" + agentKey()
}

type state struct {
	APIToken string `json:"api_token"`
}

func loadState() state {
	var s state
	if b, err := os.ReadFile(filepath.Join(stateDir(), "agent.json")); err == nil {
		_ = json.Unmarshal(b, &s)
	}
	return s
}

func saveState(s state) error {
	if err := os.MkdirAll(stateDir(), 0o700); err != nil {
		return err
	}
	b, _ := json.MarshalIndent(s, "", "  ")
	return os.WriteFile(filepath.Join(stateDir(), "agent.json"), b, 0o600)
}

// loadConfig puts the installer's url/tenant/enroll/proxy into the env (a Windows
// service does not reliably inherit Machine env set just before it starts).
func loadConfig() { loadConfigFrom(stateDir()) }

// loadConfigFrom: this agent's own config.json wins over inherited env. The OS agent's
// Windows installer sets Machine-level AVA_URL/AVA_ENROLL; a software agent service
// inherits them after a reboot and would otherwise enroll with the OS agent's spent token.
func loadConfigFrom(dir string) {
	b, err := os.ReadFile(filepath.Join(dir, "config.json"))
	if err != nil {
		return
	}
	var c struct{ URL, Tenant, Enroll, Proxy string }
	if err := json.Unmarshal(stripBOM(b), &c); err != nil {
		// without it the service falls back to inherited env (the OS agent's spent AVA_ENROLL -> 401 on enroll)
		logf("config.json in %s is not valid JSON, so its URL/tenant/enrollment token are NOT used: %v", dir, err)
		return
	}
	for k, v := range map[string]string{"AVA_URL": c.URL, "AVA_TENANT": c.Tenant, "AVA_ENROLL": c.Enroll, "HTTPS_PROXY": c.Proxy} {
		if v != "" {
			_ = os.Setenv(k, v)
		}
	}
}

// stripBOM drops a leading UTF-8 byte-order mark: Windows PowerShell 5.1 `Set-Content -Encoding UTF8` and Notepad
// write one, and encoding/json rejects it.
func stripBOM(b []byte) []byte { return bytes.TrimPrefix(b, []byte("\xef\xbb\xbf")) }

// fetchedBy marks a local.json written from a saved login fetched from CAIVA (option B); one typed on the server
// (option A, the installer prompt) has no such mark and is never touched by the agent.
const fetchedBy = "caiva"

// fetchSavedLogin asks CAIVA for the saved login bound to this agent's software asset (its own api token; the
// server refuses every other agent) and keeps it in dir/local.json. The values are never logged.
// CAIVA cannot test it (the database is usually reachable only from this server), so the agent does: `test` signs in
// with it, the result goes back to CAIVA, and a login that fails never replaces the current local.json.
func fetchSavedLogin(token, dir string, test func(collectors.Config) error) {
	rb, code, err := call("GET", "/api/agents/software-agents/login", token, nil)
	if err != nil {
		return
	}
	p := filepath.Join(dir, "local.json")
	switch code {
	case 200:
		var f collectors.Config
		if json.Unmarshal(rb, &f) != nil || f.User == "" {
			logf("saved login: unreadable reply")
			return
		}
		var cfg collectors.Config // the operator's binary / config-path overrides stay; the fetched login replaces the rest
		if b, e := os.ReadFile(p); e == nil {
			_ = json.Unmarshal(stripBOM(b), &cfg)
		}
		cfg.User, cfg.Password = f.User, f.Password
		if f.Host != "" {
			cfg.Host = f.Host
		}
		if f.Port != 0 {
			cfg.Port = f.Port
		}
		if f.Database != "" {
			cfg.Database = f.Database
		}
		if terr := test(cfg); terr != nil {
			msg := terr.Error()
			if f.Password != "" {
				msg = strings.ReplaceAll(msg, f.Password, "***")
			}
			logf("saved login: the agent's test failed, keeping the current local.json: %s", msg)
			_, _, _ = call("POST", "/api/agents/software-agents/login/result", token, map[string]any{"ok": false, "error": msg})
			return
		}
		_, _, _ = call("POST", "/api/agents/software-agents/login/result", token, map[string]any{"ok": true})
		merged, _ := json.Marshal(cfg)
		changed, werr := writeFetchedLogin(p, merged)
		if werr != nil {
			logf("saved login: could not store it: %v", werr)
		} else if changed {
			logf("saved login: stored in local.json (this server only)")
		}
	case 403, 404:
		if removeFetchedLogin(p) {
			logf("saved login: no longer bound in CAIVA; removed the fetched copy")
		}
	}
}

// writeFetchedLogin writes the fetched login as local.json (0600, no BOM, marked as fetched). True when it changed.
func writeFetchedLogin(p string, body []byte) (bool, error) {
	var m map[string]any
	if err := json.Unmarshal(body, &m); err != nil {
		return false, fmt.Errorf("unreadable login reply")
	}
	if u, _ := m["user"].(string); u == "" {
		return false, fmt.Errorf("the reply has no user")
	}
	m["source"] = fetchedBy
	out, _ := json.Marshal(m)
	if old, err := os.ReadFile(p); err == nil && bytes.Equal(stripBOM(old), out) {
		return false, nil
	}
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return false, err
	}
	tmp := p + ".tmp"
	if err := os.WriteFile(tmp, out, 0o600); err != nil {
		return false, err
	}
	return true, os.Rename(tmp, p)
}

// removeFetchedLogin deletes local.json only when the agent itself wrote it from CAIVA.
func removeFetchedLogin(p string) bool {
	b, err := os.ReadFile(p)
	if err != nil {
		return false
	}
	var m map[string]any
	if json.Unmarshal(stripBOM(b), &m) != nil || m["source"] != fetchedBy {
		return false
	}
	return os.Remove(p) == nil
}

// localConfig is the operator's optional local.json (DB login, binary/config path).
func localConfig() collectors.Config {
	var c collectors.Config
	if b, err := os.ReadFile(filepath.Join(stateDir(), "local.json")); err == nil {
		if err := json.Unmarshal(stripBOM(b), &c); err != nil {
			logf("local.json is not valid JSON: %v", err)
		}
	}
	return c
}

// ── logging: stdout + a size-capped agent.log the operator can read ─────────────
var logger *log.Logger

func initLog() {
	w := io.Writer(os.Stdout)
	_ = os.MkdirAll(stateDir(), 0o700)
	p := filepath.Join(stateDir(), "agent.log")
	if st, err := os.Stat(p); err == nil && st.Size() > 5<<20 {
		_ = os.Rename(p, p+".1")
	}
	if f, err := os.OpenFile(p, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err == nil {
		w = io.MultiWriter(os.Stdout, f)
	}
	logger = log.New(w, "", log.LstdFlags|log.LUTC)
}

func logf(format string, a ...any) {
	if logger == nil {
		fmt.Printf(format+"\n", a...)
		return
	}
	logger.Printf(format, a...)
}

// ── HTTP (TLS 1.2+, system roots, honours HTTPS_PROXY) ──────────────────────────
var httpc = &http.Client{
	Timeout:   120 * time.Second,
	Transport: &http.Transport{Proxy: http.ProxyFromEnvironment, TLSClientConfig: &tls.Config{MinVersion: tls.VersionTLS12}},
}

func base() string { return strings.TrimRight(os.Getenv("AVA_URL"), "/") }

func call(method, path, bearer string, payload any) ([]byte, int, error) {
	var body io.Reader
	if payload != nil {
		b, _ := json.Marshal(payload)
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequest(method, base()+path, body)
	if err != nil {
		return nil, 0, err
	}
	req.Header.Set("Content-Type", "application/json")
	if t := os.Getenv("AVA_TENANT"); t != "" {
		req.Header.Set("X-Tenant-Slug", t)
	}
	if bearer != "" {
		req.Header.Set("Authorization", "Bearer "+bearer)
	}
	resp, err := httpc.Do(req)
	if err != nil {
		return nil, 0, err
	}
	defer resp.Body.Close()
	rb, _ := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	return rb, resp.StatusCode, nil
}

func hostIP() string {
	c, err := net.Dial("udp", "8.8.8.8:80")
	if err != nil {
		return ""
	}
	defer c.Close()
	if a, ok := c.LocalAddr().(*net.UDPAddr); ok && a.IP.To4() != nil && !a.IP.IsLoopback() && !a.IP.IsLinkLocalUnicast() {
		return a.IP.String()
	}
	return ""
}

func enroll() (string, error) {
	tok := os.Getenv("AVA_ENROLL")
	if tok == "" {
		return "", fmt.Errorf("no enrollment token and no saved api_token")
	}
	host, _ := os.Hostname()
	rb, code, err := call("POST", "/api/agents/enroll", "", map[string]any{
		"enrollment_token": tok, "hostname": host, "os_family": runtime.GOOS,
		"agent_version": swVersion, "ip_address": hostIP(),
	})
	if err != nil {
		return "", err
	}
	if code != 200 {
		return "", fmt.Errorf("enroll failed (%d): %s", code, string(rb))
	}
	var r struct {
		APIToken string `json:"api_token"`
	}
	if json.Unmarshal(rb, &r) != nil || r.APIToken == "" {
		return "", fmt.Errorf("enroll: bad response")
	}
	return r.APIToken, nil
}

// loadAppSpec fetches what the app agent should look for (server-defined, so a new
// product needs no rebuild) and caches it; the cached copy covers a server outage.
func loadAppSpec(token string) {
	cache := filepath.Join(stateDir(), "app-spec.json")
	if rb, code, err := call("GET", "/api/agents/software-agents/app-spec", token, nil); err == nil && code == 200 {
		_ = os.WriteFile(cache, rb, 0o600)
	} else {
		logf("app spec fetch failed (%d): %v", code, err)
	}
	if s, err := collectors.LoadAppSpec(cache); err == nil {
		collectors.CurrentApp = s
	}
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}

func validKey(k string) bool {
	if k == "" || len(k) > 40 {
		return false
	}
	for _, c := range k {
		if !(c >= 'a' && c <= 'z' || c >= '0' && c <= '9' || c == '-') {
			return false
		}
	}
	return true
}

func report(col *collectors.Collector, token string) error {
	if profile == "app" {
		loadAppSpec(token)
	}
	rep, err := col.Collect(localConfig())
	if err != nil {
		return fmt.Errorf("collect: %w", err)
	}
	host, _ := os.Hostname()
	rb, code, err := call("POST", "/api/agents/software-agents/report", token, map[string]any{
		"software_key": agentKey(), "hostname": host, "ip_address": hostIP(), "os_family": runtime.GOOS,
		"agent_version": swVersion, "product": rep.Product, "version": rep.Version, "edition": rep.Edition,
		"ports": rep.Ports, "config_paths": rep.ConfigPaths, "properties": rep.Props,
	})
	if err != nil {
		return err
	}
	if code != 200 {
		return fmt.Errorf("report failed (%d): %s", code, string(rb))
	}
	logf("reported %s %s (ports %v)", rep.Product, rep.Version, rep.Ports)
	return nil
}

func heartbeat(token string) int {
	_, code, err := call("POST", "/api/agents/heartbeat", token, map[string]any{})
	if err != nil {
		logf("heartbeat error: %v", err)
	}
	return code
}

// ── CIS jobs: SQL (databases), shell (Linux), PowerShell (Windows) ───────────────
type job struct {
	RunID  int    `json:"run_id"`
	RuleID string `json:"rule_id"`
	Win    *struct {
		Shell   string `json:"shell"`
		Command string `json:"command"`
		Timeout int    `json:"timeout"`
	} `json:"win"`
	Sh *struct {
		Command string `json:"command"`
		Timeout int    `json:"timeout"`
	} `json:"sh"`
	SQL *struct {
		SQL     string `json:"sql"`
		Timeout int    `json:"timeout"`
	} `json:"sql"`
}

type result struct {
	RunID      int        `json:"run_id"`
	Stdout     string     `json:"stdout,omitempty"`
	Stderr     string     `json:"stderr,omitempty"`
	ExitStatus *int       `json:"exit_status,omitempty"`
	Rows       [][]string `json:"rows,omitempty"`
	RowCount   *int       `json:"rowcount,omitempty"`
	Error      string     `json:"error,omitempty"`
}

func cut(s string, n int) string {
	if len(s) > n {
		return s[:n]
	}
	return s
}

func runShell(timeout int, name string, args ...string) result {
	if timeout <= 0 {
		timeout = 60
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(timeout)*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	collectors.KillTreeOnTimeout(cmd)
	var so, se bytes.Buffer
	cmd.Stdout, cmd.Stderr = &so, &se
	rc := 0
	if err := cmd.Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			rc = ee.ExitCode()
		} else {
			rc = -1
		}
	}
	return result{ExitStatus: &rc, Stdout: cut(so.String(), 65536), Stderr: cut(se.String(), 8192)}
}

func runJob(col *collectors.Collector, j job) (result, bool) {
	switch {
	case j.SQL != nil && col.Query != nil:
		rows, err := col.Query(localConfig(), j.SQL.SQL)
		if err != nil {
			return result{RunID: j.RunID, Error: cut(err.Error(), 2000)}, true
		}
		n := len(rows)
		if len(rows) > 20 {
			rows = rows[:20]
		}
		return result{RunID: j.RunID, Rows: rows, RowCount: &n}, true
	case j.Sh != nil && runtime.GOOS != "windows":
		r := runShell(j.Sh.Timeout, "/bin/sh", "-c", j.Sh.Command)
		r.RunID = j.RunID
		return r, true
	case j.Win != nil && runtime.GOOS == "windows":
		var r result
		if strings.EqualFold(j.Win.Shell, "cmd") {
			r = runShell(j.Win.Timeout, "cmd", "/c", j.Win.Command)
		} else {
			r = runShell(j.Win.Timeout, "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", j.Win.Command)
		}
		r.RunID = j.RunID
		return r, true
	case j.Sh != nil || j.Win != nil:
		rc := -1 // a check for the other OS family: indeterminate, never a pass
		return result{RunID: j.RunID, ExitStatus: &rc, Stderr: "check is not runnable on " + runtime.GOOS}, true
	}
	return result{}, false
}

func postResults(token string, rs []result) {
	if len(rs) == 0 {
		return
	}
	rb, code, err := call("POST", "/api/agents/jobs/results", token, map[string]any{"results": rs})
	if err != nil || code != 200 {
		logf("results post failed (%d): %v %s", code, err, cut(string(rb), 300))
		return
	}
	logf("CIS: reported %d rule result(s)", len(rs))
}

func cisRun(col *collectors.Collector, token string) {
	rb, code, err := call("GET", "/api/agents/jobs", token, nil)
	if err != nil || code != 200 {
		return
	}
	var jr struct {
		Jobs []job `json:"jobs"`
	}
	if json.Unmarshal(rb, &jr) != nil || len(jr.Jobs) == 0 {
		return
	}
	logf("CIS: %d rule(s) to check", len(jr.Jobs))
	var batch []result
	for _, j := range jr.Jobs {
		if r, ok := runJob(col, j); ok {
			batch = append(batch, r)
		}
		if len(batch) >= 25 {
			postResults(token, batch)
			batch = nil
			heartbeat(token)
		}
	}
	postResults(token, batch)
}

func main() {
	if profile == "" {
		profile = os.Getenv("AVA_PROFILE")
	}
	for i, a := range os.Args {
		if a == "--app" && i+1 < len(os.Args) {
			appKey = os.Args[i+1]
		}
	}
	if profile == "app" && !validKey(appKey) {
		fmt.Fprintln(os.Stderr, "the application agent needs --app <key>")
		os.Exit(2)
	}
	col := collectors.Get(profile)
	if col == nil {
		fmt.Fprintf(os.Stderr, "unknown software profile %q (built-in: %s)\n", profile, strings.Join(collectors.Keys(), ", "))
		os.Exit(2)
	}
	loadConfig()
	initLog()
	if contains(os.Args[1:], "collect") { // local dry run: print what would be reported, send nothing
		if profile == "app" {
			spec, err := collectors.LoadAppSpec(os.Getenv("AVA_APP_SPEC"))
			if err != nil {
				fmt.Fprintln(os.Stderr, "set AVA_APP_SPEC to a spec file:", err)
				os.Exit(1)
			}
			collectors.CurrentApp = spec
		}
		rep, err := col.Collect(localConfig())
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		b, _ := json.MarshalIndent(rep, "", "  ")
		fmt.Println(string(b))
		return
	}
	if runtime.GOOS == "windows" && isWindowsService() {
		runService(col)
		return
	}
	runAgent(col, nil)
}

// runAgent: enroll once, report, run pending CIS rules, then loop (15 s job poll,
// 5 min heartbeat, hourly re-report). Returns when stop closes (Windows service).
func runAgent(col *collectors.Collector, stop <-chan struct{}) {
	if base() == "" {
		logf("AVA_URL is required")
		return
	}
	logf("CAIVA %s agent %s starting (profile %s %s)", col.Name, swVersion, profile, appKey)
	st := loadState()
	if st.APIToken == "" {
		tok, err := enroll()
		if err != nil {
			logf("enroll error: %v", err)
			return
		}
		st.APIToken = tok
		if err := saveState(st); err != nil {
			logf("warning: could not persist token: %v", err)
		}
		logf("enrolled OK")
	}
	doReport := func() {
		if col.Query != nil { // databases: a saved login bound in CAIVA (option B) is fetched before each report
			fetchSavedLogin(st.APIToken, stateDir(), func(c collectors.Config) error { _, err := col.Query(c, "SELECT 1"); return err })
		}
		if err := report(col, st.APIToken); err != nil {
			logf("report error: %v", err)
			if strings.Contains(err.Error(), "(401)") && os.Getenv("AVA_ENROLL") != "" {
				if tok, e := enroll(); e == nil {
					st.APIToken = tok
					_ = saveState(st)
					_ = report(col, st.APIToken)
				}
			}
		}
	}
	doReport()
	cisRun(col, st.APIToken)
	if os.Getenv("AVA_ONCE") == "1" {
		return
	}
	jobs := time.NewTicker(15 * time.Second)
	hb := time.NewTicker(5 * time.Minute)
	defer jobs.Stop()
	defer hb.Stop()
	beats := 0
	for {
		select {
		case <-stop:
			return
		case <-jobs.C:
			cisRun(col, st.APIToken)
		case <-hb.C:
			heartbeat(st.APIToken)
			if beats++; beats >= 12 {
				beats = 0
				doReport()
			}
		}
	}
}
