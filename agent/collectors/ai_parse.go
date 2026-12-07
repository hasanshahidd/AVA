// AI Discovery (F2): the pure parsers behind the OS agent's AI sweep (agent/ai_collect.go).
//
// Everything here turns command output, loopback API replies or config files into the
// allow-listed fields the server stores (grc/modules/ai_inventory/service.py clean_item):
// names, versions, sizes, ports with their bind address, MCP server names + command base
// name + bare package name. Never file contents of models, env values, API keys or full
// user paths. No I/O in this file, so every parser has a table test.
package collectors

import (
	"bytes"
	"encoding/json"
	"net"
	"path"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"
)

// ── catalogue (GET /api/agents/ai-catalogue) ─────────────────────────────────────

// AICatalogue is the part of the server's AI catalogue the agent uses.
type AICatalogue struct {
	Version string    `json:"version"`
	Enabled *bool     `json:"enabled"`
	Entries []AIEntry `json:"entries"`
}

// AIEntry is one catalogue product (keys as served by catalogue.get_catalogue()).
type AIEntry struct {
	Key       string              `json:"key"`
	Name      string              `json:"name"`
	Category  string              `json:"category"`
	Match     string              `json:"match"`
	Publisher string              `json:"publisher"`
	Needles   []string            `json:"needles"`
	Procs     []string            `json:"procs"`
	Paths     map[string][]string `json:"paths"`
	Ports     []int               `json:"ports"`
	Pip       []string            `json:"pip"`
	ModelExt  []string            `json:"model_ext"`
	ModelDirs map[string][]string `json:"model_dirs"`
	MCPPaths  map[string][]string `json:"mcp_paths"`
}

// ParseCatalogue decodes a catalogue reply (or the cached copy). An object with neither
// entries nor an enabled flag is not a catalogue.
func ParseCatalogue(b []byte) (*AICatalogue, error) {
	var c AICatalogue
	if err := json.Unmarshal(bytes.TrimPrefix(b, []byte("\xef\xbb\xbf")), &c); err != nil {
		return nil, err
	}
	if c.Entries == nil && c.Enabled == nil {
		return nil, errNotFound("AI catalogue")
	}
	return &c, nil
}

// On reports whether a sweep should run: AI Discovery is on for the tenant and there is something to match.
func (c *AICatalogue) On() bool {
	return c != nil && (c.Enabled == nil || *c.Enabled) && len(c.Entries) > 0
}

// ── installed-software matching (mirror of catalogue.match_software) ────────────

type aiRule struct {
	re  *regexp.Regexp
	key string
}

// AIMatcher maps an installed-program name (then its publisher) to a catalogue key.
type AIMatcher struct{ names, pubs []aiRule }

// NewAIMatcher compiles the catalogue's name / publisher patterns (case-insensitive, like the server).
func NewAIMatcher(entries []AIEntry) *AIMatcher {
	m := &AIMatcher{}
	for _, e := range entries {
		if r := aiCompile(e.Match); r != nil {
			m.names = append(m.names, aiRule{r, e.Key})
		}
		if r := aiCompile(e.Publisher); r != nil {
			m.pubs = append(m.pubs, aiRule{r, e.Key})
		}
	}
	return m
}

func aiCompile(p string) *regexp.Regexp {
	if p == "" {
		return nil
	}
	r, err := regexp.Compile("(?i)" + p)
	if err != nil {
		return nil // a pattern RE2 cannot express is skipped, never approximated
	}
	return r
}

// Match returns the catalogue key for (name, publisher), or "". Name patterns first, then publisher.
func (m *AIMatcher) Match(name, publisher string) string {
	n := strings.Join(strings.Fields(name), " ")
	p := strings.Join(strings.Fields(publisher), " ")
	if n == "" {
		return ""
	}
	for _, r := range m.names {
		if r.re.MatchString(n) {
			return r.key
		}
	}
	if p != "" {
		for _, r := range m.pubs {
			if r.re.MatchString(p) {
				return r.key
			}
		}
	}
	return ""
}

// AIInstall is one installed program: Source "reg" (uninstall key), "appx" or "app" (macOS bundle).
type AIInstall struct {
	Source    string
	Name      string
	Version   string
	Publisher string
	Users     []string
}

// MatchInstall matches an install. Appx names are identifiers ("Microsoft.Copilot",
// "OpenAI.ChatGPT-Desktop"), so they are tried as words and without the vendor prefix,
// and the publisher comes from the certificate subject's CN.
func (m *AIMatcher) MatchInstall(in AIInstall) string {
	if in.Source != "appx" {
		return m.Match(in.Name, in.Publisher)
	}
	names := []string{strings.ReplaceAll(in.Name, ".", " ")}
	if i := strings.IndexByte(in.Name, '.'); i >= 0 {
		names = append(names, in.Name[i+1:])
	}
	for _, n := range names {
		if k := m.Match(n, ""); k != "" {
			return k
		}
	}
	return m.Match(in.Name, AppxPublisher(in.Publisher))
}

// AppxPublisher returns the CN of an Appx publisher subject ("CN=OpenAI OpCo, LLC, O=..." -> "OpenAI OpCo").
func AppxPublisher(subject string) string {
	for _, part := range strings.Split(subject, ",") {
		part = strings.TrimSpace(part)
		if len(part) > 3 && strings.EqualFold(part[:3], "CN=") {
			return strings.Trim(part[3:], `"`)
		}
	}
	return ""
}

// ParseWinInstalls reads the agent's install script output: one record per line,
// fields separated by \x1f: source, name, version, publisher, users (comma list).
func ParseWinInstalls(out string) []AIInstall {
	var rows []AIInstall
	for _, line := range strings.Split(out, "\n") {
		f := strings.Split(strings.TrimRight(line, "\r"), "\x1f")
		if len(f) < 5 || strings.TrimSpace(f[1]) == "" {
			continue
		}
		in := AIInstall{Source: f[0], Name: strings.TrimSpace(f[1]), Version: strings.TrimSpace(f[2]),
			Publisher: strings.TrimSpace(f[3])}
		for _, u := range strings.Split(f[4], ",") {
			if u = CleanUser(u); u != "" {
				in.Users = append(in.Users, u)
			}
		}
		rows = append(rows, in)
	}
	return rows
}

// ParsePlistVersion reads `defaults read <app>/Contents/Info CFBundleShortVersionString`.
func ParsePlistVersion(out string) string {
	v := strings.TrimSpace(strings.SplitN(strings.TrimSpace(out), "\n", 2)[0])
	if v == "" || len(v) > 64 || strings.ContainsAny(v, " \t") {
		return ""
	}
	return v
}

// ── processes ────────────────────────────────────────────────────────────────────

// AIProc is one running process. Path stays on the host (it is only matched locally).
type AIProc struct {
	PID  int
	Name string
	User string
	Path string
}

// CleanUser drops a DOMAIN\ prefix ("NT AUTHORITY\SYSTEM" -> "SYSTEM").
func CleanUser(u string) string {
	u = strings.TrimSpace(u)
	if i := strings.LastIndex(u, `\`); i >= 0 {
		u = u[i+1:]
	}
	return u
}

// ProcName is the comparable form of a process or executable name: base name, lower case, no ".exe".
func ProcName(s string) string {
	s = strings.TrimSpace(s)
	if i := strings.LastIndexAny(s, `/\`); i >= 0 {
		s = s[i+1:]
	}
	return strings.TrimSuffix(strings.ToLower(s), ".exe")
}

// ParseWinProcs reads "pid|name|user|path" lines.
func ParseWinProcs(out string) []AIProc {
	var rows []AIProc
	for _, line := range strings.Split(out, "\n") {
		f := strings.SplitN(strings.TrimSpace(line), "|", 4)
		if len(f) < 2 || strings.TrimSpace(f[1]) == "" {
			continue
		}
		pid, err := strconv.Atoi(strings.TrimSpace(f[0]))
		if err != nil {
			continue
		}
		p := AIProc{PID: pid, Name: strings.TrimSpace(f[1])}
		if len(f) > 2 {
			p.User = CleanUser(f[2])
		}
		if len(f) > 3 {
			p.Path = strings.TrimSpace(f[3])
		}
		rows = append(rows, p)
	}
	return rows
}

// ParsePsProcs reads macOS `ps -axo pid=,user=,comm=` (comm is the executable path and may hold spaces).
func ParsePsProcs(out string) []AIProc {
	var rows []AIProc
	for _, line := range strings.Split(out, "\n") {
		pidS, rest, ok := strings.Cut(strings.TrimSpace(line), " ")
		if !ok {
			continue
		}
		user, exe, ok := strings.Cut(strings.TrimLeft(rest, " "), " ")
		exe = strings.TrimSpace(exe)
		pid, err := strconv.Atoi(pidS)
		if !ok || err != nil || exe == "" {
			continue
		}
		p := AIProc{PID: pid, Name: path.Base(exe), User: user}
		if strings.HasPrefix(exe, "/") {
			p.Path = exe
		}
		rows = append(rows, p)
	}
	return rows
}

// ── listening TCP sockets with their bind address ───────────────────────────────

// AIListen is one listening TCP socket. PID / Proc are for local attribution only (never sent).
type AIListen struct {
	Port int    `json:"port"`
	Bind string `json:"bind"`
	PID  int    `json:"-"`
	Proc string `json:"-"`
}

// NormBind turns a socket's local address into the bind the server compares:
// "*" (any) -> "0.0.0.0", brackets and %zone dropped, IPv4-mapped IPv6 -> IPv4.
func NormBind(h string) string {
	h = strings.TrimSuffix(strings.TrimPrefix(strings.TrimSpace(h), "["), "]")
	if i := strings.IndexByte(h, '%'); i >= 0 {
		h = h[:i]
	}
	if h == "*" || h == "" {
		return "0.0.0.0"
	}
	if ip := net.ParseIP(h); ip != nil {
		if v4 := ip.To4(); v4 != nil {
			return v4.String()
		}
		return ip.String()
	}
	return h
}

func aiHostPort(s string) (string, int, bool) {
	i := strings.LastIndex(s, ":")
	if i <= 0 {
		return "", 0, false
	}
	p := atoi(s[i+1:])
	if p < 1 || p > 65535 {
		return "", 0, false
	}
	return NormBind(s[:i]), p, true
}

// ParseSSListen reads `ss -ltnp[H]` (users:(("name",pid=N,fd=M))) or `netstat -ltnp` (N/name) lines.
// Header lines fall out because their 4th field is not host:port.
func ParseSSListen(out string) []AIListen {
	var rows []AIListen
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		if len(f) < 4 {
			continue
		}
		bind, port, ok := aiHostPort(f[3])
		if !ok {
			continue
		}
		l := AIListen{Port: port, Bind: bind}
		if i := strings.Index(line, "users:(("); i >= 0 {
			seg := line[i:]
			l.Proc = aiQuoted(seg)
			if j := strings.Index(seg, "pid="); j >= 0 {
				l.PID = aiLeadingInt(seg[j+4:])
			}
		} else if pid, name, ok := strings.Cut(f[len(f)-1], "/"); ok {
			l.PID, l.Proc = atoi(pid), name
		}
		rows = append(rows, l)
	}
	return aiDedupListen(rows)
}

// ParseLsofListen reads `lsof -nP -iTCP -sTCP:LISTEN +c 0` (COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME (LISTEN)).
func ParseLsofListen(out string) []AIListen {
	var rows []AIListen
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		if len(f) < 9 || f[0] == "COMMAND" {
			continue
		}
		name := f[len(f)-1]
		if name == "(LISTEN)" {
			name = f[len(f)-2]
		}
		bind, port, ok := aiHostPort(name)
		if !ok {
			continue
		}
		rows = append(rows, AIListen{Port: port, Bind: bind, PID: atoi(f[1]), Proc: strings.ReplaceAll(f[0], `\x20`, " ")})
	}
	return aiDedupListen(rows)
}

// ParseWinListen reads "LocalAddress|LocalPort|OwningProcess" lines (Get-NetTCPConnection -State Listen).
func ParseWinListen(out string) []AIListen {
	var rows []AIListen
	for _, line := range strings.Split(out, "\n") {
		f := strings.Split(strings.TrimSpace(line), "|")
		if len(f) < 3 {
			continue
		}
		port := atoi(f[1])
		if port < 1 || port > 65535 || strings.TrimSpace(f[0]) == "" {
			continue
		}
		rows = append(rows, AIListen{Port: port, Bind: NormBind(f[0]), PID: atoi(f[2])})
	}
	return aiDedupListen(rows)
}

func aiDedupListen(rows []AIListen) []AIListen {
	type k struct {
		port, pid int
		bind      string
	}
	seen := map[k]bool{}
	var out []AIListen
	for _, r := range rows {
		if !seen[k{r.Port, r.PID, r.Bind}] {
			seen[k{r.Port, r.PID, r.Bind}] = true
			out = append(out, r)
		}
	}
	return out
}

func aiQuoted(s string) string {
	i := strings.IndexByte(s, '"')
	if i < 0 {
		return ""
	}
	j := strings.IndexByte(s[i+1:], '"')
	if j < 0 {
		return ""
	}
	return s[i+1 : i+1+j]
}

func aiLeadingInt(s string) int {
	end := 0
	for end < len(s) && s[end] >= '0' && s[end] <= '9' {
		end++
	}
	return atoi(s[:end])
}

// ── models ───────────────────────────────────────────────────────────────────────

// AIModel is one model: a name, its size when known, and for files the label of the root it was found under.
type AIModel struct {
	Name      string `json:"name"`
	SizeBytes *int64 `json:"size_bytes"`
	RootLabel string `json:"root_label,omitempty"`
}

// ParseOllamaTags reads Ollama's GET /api/tags. ok is false when the reply is not Ollama's shape.
func ParseOllamaTags(b []byte) ([]AIModel, bool) {
	var r struct {
		Models *[]struct {
			Name  string `json:"name"`
			Model string `json:"model"`
			Size  *int64 `json:"size"`
		} `json:"models"`
	}
	if json.Unmarshal(b, &r) != nil || r.Models == nil {
		return nil, false
	}
	var out []AIModel
	for _, m := range *r.Models {
		n := strings.TrimSpace(m.Name)
		if n == "" {
			n = strings.TrimSpace(m.Model)
		}
		if n != "" {
			out = append(out, AIModel{Name: n, SizeBytes: m.Size})
		}
	}
	return out, true
}

// ParseOllamaVersion reads Ollama's GET /api/version ({"version":"0.5.7"}).
func ParseOllamaVersion(b []byte) string {
	var r struct {
		Version string `json:"version"`
	}
	if json.Unmarshal(b, &r) != nil {
		return ""
	}
	return ParsePlistVersion(r.Version)
}

// ParseOpenAIModels reads an OpenAI-compatible GET /v1/models (LM Studio). ok is false for any other shape.
func ParseOpenAIModels(b []byte) ([]AIModel, bool) {
	var r struct {
		Data *[]struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if json.Unmarshal(b, &r) != nil || r.Data == nil {
		return nil, false
	}
	var out []AIModel
	for _, m := range *r.Data {
		if id := strings.TrimSpace(m.ID); id != "" {
			out = append(out, AIModel{Name: id})
		}
	}
	return out, true
}

// OllamaManifestName turns a path under Ollama's models/manifests (registry/namespace/model/tag,
// forward slashes) into the name Ollama shows: "llama3:8b", "user/model:tag", "hf.co/org/repo:tag".
// Only directory and file names are used; the manifest is never opened.
func OllamaManifestName(rel string) string {
	p := strings.Split(rel, "/")
	if len(p) != 4 {
		return ""
	}
	for _, s := range p {
		if s == "" {
			return ""
		}
	}
	if p[0] == "registry.ollama.ai" {
		if p[1] == "library" {
			return p[2] + ":" + p[3]
		}
		return p[1] + "/" + p[2] + ":" + p[3]
	}
	return p[0] + "/" + p[1] + "/" + p[2] + ":" + p[3]
}

// HFModelName names a model file found under a root (forward-slash relative path). In a Hugging Face
// hub cache (models--org--repo/snapshots/<rev>/file) the repo id is kept ("org/repo/file"); anywhere
// else only the file name.
func HFModelName(rel string) string {
	p := strings.Split(rel, "/")
	if len(p) >= 4 && strings.HasPrefix(p[0], "models--") && p[1] == "snapshots" {
		return strings.ReplaceAll(strings.TrimPrefix(p[0], "models--"), "--", "/") + "/" + strings.Join(p[3:], "/")
	}
	return p[len(p)-1]
}

// RootLabel labels a model root without a user path: relative to the owner's home
// (".ollama/models"), else the path without its volume / leading slash. Both forward-slash.
func RootLabel(root, home string) string {
	r := strings.ReplaceAll(root, `\`, "/")
	h := strings.TrimRight(strings.ReplaceAll(home, `\`, "/"), "/")
	if h != "" && len(r) > len(h) && strings.EqualFold(r[:len(h)+1], h+"/") {
		return strings.Trim(r[len(h)+1:], "/")
	}
	if len(r) >= 2 && r[1] == ':' {
		r = r[2:]
	}
	return strings.Trim(r, "/")
}

// ── Python packages (dist-info / egg-info directory names; nothing is executed or opened) ──

var pipSep = regexp.MustCompile(`[-_.]+`)

// PipName normalises a distribution name (PEP 503): lower case, runs of -_. become "-".
func PipName(s string) string {
	return pipSep.ReplaceAllString(strings.ToLower(strings.TrimSpace(s)), "-")
}

// ParseDistInfo reads "llama_cpp_python-0.2.20.dist-info" / "foo-1.0-py3.8.egg-info" -> (name, version).
func ParseDistInfo(dir string) (string, string, bool) {
	var stem string
	switch {
	case strings.HasSuffix(dir, ".dist-info"):
		stem = strings.TrimSuffix(dir, ".dist-info")
	case strings.HasSuffix(dir, ".egg-info"):
		stem = strings.TrimSuffix(dir, ".egg-info")
	default:
		return "", "", false
	}
	name, rest, ok := strings.Cut(stem, "-")
	if !ok || name == "" {
		return "", "", false
	}
	ver, _, _ := strings.Cut(rest, "-") // egg-info: version-pyX.Y
	return PipName(name), ver, true
}

// ── MCP configs (Claude Desktop, Cursor, Windsurf, VS Code, Claude Code) ────────

// AIMCPServer is one MCP server: its name and "exe package". env, args, urls and headers are never kept.
type AIMCPServer struct {
	Name    string `json:"name"`
	Command string `json:"command,omitempty"`
}

const aiMaxMCP = 50

// ParseMCPConfig reads the MCP servers out of a config file: "mcpServers" (Claude Desktop, Cursor,
// Windsurf, Claude Code), "servers" (VS Code mcp.json), "mcp.servers" (VS Code settings.json, JSONC)
// and Claude Code's per-project "projects.*.mcpServers". Everything else in the file is ignored.
func ParseMCPConfig(b []byte) ([]AIMCPServer, error) {
	b = bytes.TrimPrefix(b, []byte("\xef\xbb\xbf"))
	var top map[string]json.RawMessage
	if err := json.Unmarshal(b, &top); err != nil {
		if json.Unmarshal(StripJSONC(b), &top) != nil {
			return nil, err
		}
	}
	out := []AIMCPServer{}
	seen := map[AIMCPServer]bool{}
	add := func(raw json.RawMessage) {
		var servers map[string]json.RawMessage
		if len(raw) == 0 || json.Unmarshal(raw, &servers) != nil {
			return
		}
		for _, n := range aiSortedKeys(servers) {
			var s struct {
				Command any `json:"command"`
				Args    any `json:"args"`
			}
			_ = json.Unmarshal(servers[n], &s) // a non-object entry keeps its name only
			srv := AIMCPServer{Name: aiCut(strings.Join(strings.Fields(n), " "), 128), Command: MCPCommand(s.Command, s.Args)}
			if (srv.Name != "" || srv.Command != "") && !seen[srv] && len(out) < aiMaxMCP {
				seen[srv] = true
				out = append(out, srv)
			}
		}
	}
	add(top["mcpServers"])
	add(top["servers"])
	var vs struct {
		Servers json.RawMessage `json:"servers"`
	}
	if raw, ok := top["mcp"]; ok && json.Unmarshal(raw, &vs) == nil {
		add(vs.Servers)
	}
	var projects map[string]json.RawMessage
	if raw, ok := top["projects"]; ok && json.Unmarshal(raw, &projects) == nil {
		for _, k := range aiSortedKeys(projects) { // keys are project paths: never kept
			var pr struct {
				MCPServers json.RawMessage `json:"mcpServers"`
			}
			if json.Unmarshal(projects[k], &pr) == nil {
				add(pr.MCPServers)
			}
		}
	}
	return out, nil
}

func aiSortedKeys(m map[string]json.RawMessage) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

var (
	aiPkgRe  = regexp.MustCompile(`^@?[\w.-]+(/[\w.-]+)?(@[\w.^~=<>-]+)?$`)
	aiAbsRe  = regexp.MustCompile(`(?i)^([a-z]:[\\/]|[\\/]|~)`)
	aiPathRe = regexp.MustCompile(`[\\/]`)
)

// Stricter than the server: the value after a secret-named flag, and well-known token prefixes, are never a package.
var (
	aiSecretFlag = regexp.MustCompile(`(?i)^-.*(key|token|secret|passw|pwd|auth|cred|bearer)`)
	aiSecretTok  = regexp.MustCompile(`^(sk-|sk_|pk_|rk_|ghp_|gho_|ghu_|ghs_|github_pat_|glpat-|xox[abprs]-|AKIA|ASIA|hf_|AIza|ya29\.|eyJ)`)
)

// MCPCommand follows the server's _mcp_command: executable base name + the first argument that looks like a
// package ("npx @modelcontextprotocol/server-filesystem"). Every other argument (paths, URLs, tokens) is dropped,
// and so is anything that could be a credential (see aiSecretFlag / aiSecretTok).
func MCPCommand(command, args any) string {
	var toks []string
	switch c := command.(type) {
	case string:
		u := strings.Trim(strings.TrimSpace(c), `"'`)
		if aiAbsRe.MatchString(u) && !strings.ContainsAny(u[strings.LastIndexAny(u, `\/`)+1:], " \t") {
			toks = []string{u} // one absolute path whose folders hold spaces ("C:\Program Files\nodejs\npx.cmd")
		} else {
			toks = strings.Fields(c)
		}
	case float64:
		toks = []string{strconv.FormatFloat(c, 'f', -1, 64)}
	}
	if list, ok := args.([]any); ok {
		for _, a := range list {
			switch v := a.(type) {
			case string:
				toks = append(toks, v)
			case float64:
				if v == float64(int64(v)) {
					toks = append(toks, strconv.FormatInt(int64(v), 10))
				}
			}
		}
	}
	if len(toks) == 0 {
		return ""
	}
	parts := aiPathRe.Split(strings.Trim(toks[0], `"'`), -1)
	exe := aiCut(parts[len(parts)-1], 64)
	for i := 1; i < len(toks); i++ {
		t := toks[i]
		if strings.HasPrefix(t, "-") || !aiPkgRe.MatchString(t) || aiAbsRe.MatchString(t) ||
			strings.Contains(strings.SplitN(t, "@", 2)[0], "=") || aiSecretTok.MatchString(t) ||
			aiSecretFlag.MatchString(toks[i-1]) {
			continue
		}
		return exe + " " + aiCut(t, 120)
	}
	return exe
}

// StripJSONC removes // and /* */ comments and trailing commas outside strings (VS Code settings.json).
func StripJSONC(b []byte) []byte { return aiStripPass(aiStripPass(b)) } // pass 2: commas a comment hid

func aiStripPass(b []byte) []byte {
	out := make([]byte, 0, len(b))
	inStr, esc := false, false
	for i := 0; i < len(b); i++ {
		c := b[i]
		if inStr {
			out = append(out, c)
			switch {
			case esc:
				esc = false
			case c == '\\':
				esc = true
			case c == '"':
				inStr = false
			}
			continue
		}
		switch {
		case c == '"':
			inStr = true
			out = append(out, c)
		case c == '/' && i+1 < len(b) && b[i+1] == '/':
			for i+1 < len(b) && b[i+1] != '\n' {
				i++
			}
		case c == '/' && i+1 < len(b) && b[i+1] == '*':
			end := bytes.Index(b[i+2:], []byte("*/"))
			if end < 0 {
				return out
			}
			i += 2 + end + 1
		case c == ',':
			j := i + 1
			for j < len(b) && (b[j] == ' ' || b[j] == '\t' || b[j] == '\n' || b[j] == '\r') {
				j++
			}
			if j < len(b) && (b[j] == '}' || b[j] == ']') {
				continue
			}
			out = append(out, c)
		default:
			out = append(out, c)
		}
	}
	return out
}

// aiCut truncates to n runes (the server counts characters, not bytes).
func aiCut(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n])
}

// ── GPU (nvidia-smi) ─────────────────────────────────────────────────────────────

// AIGPU is one NVIDIA GPU with the base names of the processes computing on it.
type AIGPU struct {
	Model       string   `json:"model"`
	VRAMMB      *int     `json:"vram_mb"`
	AIProcesses []string `json:"ai_processes"`
}

// ParseNvidia reads `--query-gpu=uuid,name,memory.total --format=csv,noheader,nounits` and
// `--query-compute-apps=gpu_uuid,process_name --format=csv,noheader`.
func ParseNvidia(gpuCSV, appsCSV string) []AIGPU {
	procs := map[string][]string{}
	for _, line := range strings.Split(appsCSV, "\n") {
		uuid, name, ok := strings.Cut(line, ",")
		uuid, name = strings.TrimSpace(uuid), strings.TrimSpace(name)
		if !ok || name == "" || strings.HasPrefix(name, "[") {
			continue
		}
		n := ProcName(name)
		if n != "" && !aiHas(procs[uuid], n) && len(procs[uuid]) < 10 {
			procs[uuid] = append(procs[uuid], n)
		}
	}
	var out []AIGPU
	for _, line := range strings.Split(gpuCSV, "\n") {
		f := strings.Split(line, ",")
		if len(f) < 3 {
			continue
		}
		uuid := strings.TrimSpace(f[0])
		model := strings.TrimSpace(strings.Join(f[1:len(f)-1], ","))
		if model == "" {
			continue
		}
		g := AIGPU{Model: model, AIProcesses: []string{}}
		if mb, err := strconv.Atoi(strings.TrimSpace(f[len(f)-1])); err == nil && mb >= 0 {
			g.VRAMMB = &mb
		}
		if ps := procs[uuid]; ps != nil {
			g.AIProcesses = ps
		}
		out = append(out, g)
	}
	return out
}

func aiHas(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}
