package collectors

import (
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"time"
)

func init() {
	register(&Collector{Key: "apache", Name: "Apache HTTP Server", Kind: "webserver",
		OS: []string{"linux", "windows"}, Collect: apacheCollect})
	register(&Collector{Key: "nginx", Name: "Nginx", Kind: "webserver",
		OS: []string{"linux", "windows"}, Collect: nginxCollect})
}

// Directive is one config statement as written: name, raw arguments, the file it
// sits in and its enclosing block path (e.g. "http > server").
type Directive struct {
	Name    string `json:"directive"`
	Args    string `json:"value"`
	File    string `json:"file"`
	Context string `json:"context,omitempty"`
}

// ── Apache ──────────────────────────────────────────────────────────────────────

var apacheKeys = []string{"ServerTokens", "ServerSignature", "TraceEnable", "FileETag", "Timeout", "KeepAlive",
	"MaxKeepAliveRequests", "KeepAliveTimeout", "LimitRequestBody", "LimitRequestFields", "LimitRequestFieldSize",
	"LimitRequestLine", "LogLevel", "ErrorLog", "CustomLog", "LogFormat", "User", "Group", "ServerRoot", "Listen",
	"SSLProtocol", "SSLCipherSuite", "SSLHonorCipherOrder", "SSLInsecureRenegotiation", "SSLCompression",
	"SSLUseStapling", "SSLSessionTickets", "Header", "Options", "AllowOverride", "Require", "UserDir",
	"ServerAdmin", "RequestReadTimeout", "LoadModule"}

var apacheInclude = regexp.MustCompile(`(?i)^Include(Optional)?$`)

// ParseApache reads a config file and every file it Includes (globs relative to
// root), returning the directives of interest in file order.
func ParseApache(mainConf, root string, read func(string) (string, error)) ([]Directive, []string) {
	want := map[string]bool{}
	for _, k := range apacheKeys {
		want[strings.ToLower(k)] = true
	}
	var out []Directive
	var files []string
	seen := map[string]bool{}
	var walk func(path string, depth int)
	walk = func(path string, depth int) {
		if depth > 8 || seen[path] || len(files) > 300 {
			return
		}
		seen[path] = true
		body, err := read(path)
		if err != nil {
			return
		}
		files = append(files, path)
		var ctx []string
		cont := ""
		for _, raw := range strings.Split(body, "\n") {
			line := strings.TrimSpace(strings.TrimRight(raw, "\r"))
			if strings.HasSuffix(line, `\`) { // continuation line
				cont += strings.TrimSuffix(line, `\`) + " "
				continue
			}
			line, cont = strings.TrimSpace(cont+line), ""
			if line == "" || strings.HasPrefix(line, "#") {
				continue
			}
			if strings.HasPrefix(line, "</") {
				if len(ctx) > 0 {
					ctx = ctx[:len(ctx)-1]
				}
				continue
			}
			if strings.HasPrefix(line, "<") {
				ctx = append(ctx, strings.TrimSuffix(strings.TrimPrefix(line, "<"), ">"))
				continue
			}
			name, args := line, ""
			if i := strings.IndexAny(line, " \t"); i >= 0 {
				name, args = line[:i], strings.TrimSpace(line[i+1:])
			}
			if apacheInclude.MatchString(name) {
				pat := strings.Trim(args, `"`)
				if !filepath.IsAbs(pat) && root != "" {
					pat = filepath.Join(root, pat)
				}
				matches, _ := filepath.Glob(pat)
				if len(matches) == 0 && !strings.ContainsAny(pat, "*?[") {
					matches = []string{pat}
				}
				sort.Strings(matches)
				for _, m := range matches {
					walk(m, depth+1)
				}
				continue
			}
			if want[strings.ToLower(name)] {
				out = append(out, Directive{Name: name, Args: args, File: path, Context: strings.Join(ctx, " > ")})
			}
		}
	}
	walk(mainConf, 0)
	return out, files
}

// lastValues keeps the effective (last) value of each directive name, plus every
// Listen and every Options line that turns Indexes on.
func lastValues(ds []Directive) (map[string]string, []string, []Directive) {
	last := map[string]string{}
	var listen []string
	var indexes []Directive
	for _, d := range ds {
		switch strings.ToLower(d.Name) {
		case "listen":
			listen = append(listen, d.Args)
		case "options", "autoindex":
			if strings.Contains(strings.ToLower(" "+d.Args), " indexes") || strings.Contains(strings.ToLower(" "+d.Args), " +indexes") ||
				strings.EqualFold(d.Args, "on") {
				indexes = append(indexes, d)
			}
		}
		if strings.EqualFold(d.Name, "LoadModule") || strings.EqualFold(d.Name, "Header") || strings.EqualFold(d.Name, "add_header") {
			continue
		}
		last[d.Name] = d.Args
	}
	return last, listen, indexes
}

var portInListen = regexp.MustCompile(`(\d{2,5})(?:\s+\w+)?$`)

func listenPorts(vals []string) []int {
	seen := map[int]bool{}
	var ports []int
	for _, v := range vals {
		v = strings.TrimSpace(strings.TrimSuffix(firstField(v), ";"))
		m := portInListen.FindStringSubmatch(v)
		if m == nil {
			continue
		}
		if p := atoi(m[1]); p > 0 && !seen[p] {
			seen[p] = true
			ports = append(ports, p)
		}
	}
	sort.Ints(ports)
	return ports
}

// firstField is the first whitespace-separated word of s, or "" (strings.Fields(s)[0] panics on blank input).
func firstField(s string) string {
	if f := strings.Fields(s); len(f) > 0 {
		return f[0]
	}
	return ""
}

var quotedExe = regexp.MustCompile(`^\s*"([^"]+)"`)

// exePath is the executable of a service command line: the quoted path (which may hold spaces) or the first word.
func exePath(cmdline string) string {
	if m := quotedExe.FindStringSubmatch(cmdline); m != nil {
		return m[1]
	}
	return firstField(cmdline)
}

var defineRe = regexp.MustCompile(`-D\s+(\w+)="?([^"\n]*)"?`)

func apacheBinary(c Config) string {
	if c.Binary != "" {
		return c.Binary
	}
	if runtime.GOOS == "windows" {
		out, _ := PowerShell(20*time.Second, nil,
			"Get-CimInstance Win32_Service | Where-Object { $_.PathName -match 'httpd.exe' } | Select-Object -First 1 -ExpandProperty PathName")
		if p := exePath(out); strings.HasSuffix(strings.ToLower(p), "httpd.exe") {
			return p
		}
		// not a service (e.g. an Apache Lounge zip started by hand): the running process
		out, _ = PowerShell(20*time.Second, nil, "Get-Process httpd -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Path")
		if p := strings.TrimSpace(out); p != "" {
			return p
		}
		return FirstExisting(`C:\Apache24\bin\httpd.exe`)
	}
	return Which("apache2ctl", "/usr/sbin/apache2ctl", "/usr/sbin/apachectl", "/usr/sbin/httpd", "/usr/local/apache2/bin/apachectl")
}

func apacheCollect(c Config) (*Report, error) {
	r := &Report{Product: "Apache HTTP Server", Props: map[string]any{"engine": "Apache httpd", "host": "localhost"}}
	bin := apacheBinary(c)
	if bin == "" {
		r.Props["instance"] = Section(nil, errNotFound("Apache httpd binary"))
		return r, nil
	}
	vOut, _ := Combined(20*time.Second, bin, "-v")
	r.Version = FirstVersion(vOut)
	VOut, _ := Combined(20*time.Second, bin, "-V")
	defs := map[string]string{}
	for _, m := range defineRe.FindAllStringSubmatch(VOut, -1) {
		defs[m[1]] = m[2]
	}
	root := defs["HTTPD_ROOT"]
	conf := c.Conf
	if conf == "" {
		conf = defs["SERVER_CONFIG_FILE"]
		if conf != "" && !filepath.IsAbs(conf) && root != "" {
			conf = filepath.Join(root, conf)
		}
	}
	if conf == "" {
		conf = FirstExisting("/etc/apache2/apache2.conf", "/etc/httpd/conf/httpd.conf", "/usr/local/apache2/conf/httpd.conf", `C:\Apache24\conf\httpd.conf`)
	}
	// Windows builds report a compile-time root ("/apache"); a zip install lives next to its binary: <root>\bin\httpd.exe
	if runtime.GOOS == "windows" && c.Conf == "" && FirstExisting(conf) == "" {
		root = filepath.Dir(filepath.Dir(bin))
		conf = filepath.Join(root, "conf", "httpd.conf")
	}
	ds, files := ParseApache(conf, root, ReadSmall)
	last, listen, indexes := lastValues(ds)
	if sr := last["ServerRoot"]; sr != "" && root == "" {
		root = strings.Trim(sr, `"`)
	}
	r.ConfigPaths = files
	r.Ports = listenPorts(listen)
	mOut, merr := Combined(30*time.Second, bin, "-M")
	var mods []string
	for _, l := range strings.Split(mOut, "\n") {
		if f := strings.Fields(l); len(f) >= 2 && strings.HasSuffix(f[0], "_module") {
			mods = append(mods, f[0])
		}
	}
	r.Props["version"] = r.Version
	if len(r.Ports) > 0 {
		r.Props["port"] = r.Ports[0]
	}
	r.Props["instance"] = Section(map[string]any{"version": r.Version, "build": strings.TrimSpace(firstLine(vOut)),
		"server_root": root, "config_file": conf, "mpm": defs["APACHE_MPM_DIR"], "files_read": len(files)}, nil)
	r.Props["settings"] = Section(last, nil)
	r.Props["tls"] = Section(pick(last, "SSLProtocol", "SSLCipherSuite", "SSLHonorCipherOrder", "SSLInsecureRenegotiation", "SSLCompression", "SSLUseStapling", "SSLSessionTickets"), nil)
	r.Props["logging"] = Section(pick(last, "LogLevel", "ErrorLog", "CustomLog", "LogFormat"), nil)
	r.Props["listen"] = Section(listen, nil)
	r.Props["directory_listing"] = Section(indexes, nil)
	r.Props["headers"] = Section(only(ds, "Header"), nil)
	if merr == nil && len(mods) > 0 {
		sort.Strings(mods)
		r.Props["modules"] = Section(mods, nil)
	} else {
		r.Props["modules"] = Section(nil, merr)
	}
	return r, nil
}

// ── Nginx ───────────────────────────────────────────────────────────────────────

var nginxKeys = map[string]bool{"server_tokens": true, "ssl_protocols": true, "ssl_ciphers": true,
	"ssl_prefer_server_ciphers": true, "ssl_session_tickets": true, "ssl_stapling": true, "ssl_stapling_verify": true,
	"ssl_certificate": true, "ssl_dhparam": true, "add_header": true, "access_log": true, "error_log": true,
	"autoindex": true, "client_max_body_size": true, "client_body_timeout": true, "client_header_timeout": true,
	"keepalive_timeout": true, "send_timeout": true, "large_client_header_buffers": true, "user": true,
	"listen": true, "limit_req_zone": true, "limit_conn_zone": true, "limit_req": true, "limit_conn": true,
	"proxy_hide_header": true, "server_name": true, "worker_processes": true, "pid": true, "include": false,
	"return": true, "allow": true, "deny": true}

var nginxFileHeader = regexp.MustCompile(`^# configuration file (.+):$`)

// ParseNginxDump tokenizes `nginx -T` output (all files, each after a
// "# configuration file X:" banner) into directives with their block context.
func ParseNginxDump(dump string) ([]Directive, []string) {
	var out []Directive
	var files []string
	file := ""
	var ctx []string
	var tok strings.Builder
	var words []string
	flush := func() {
		if t := tok.String(); t != "" {
			words = append(words, t)
			tok.Reset()
		}
	}
	for _, raw := range strings.Split(dump, "\n") {
		line := strings.TrimRight(raw, "\r")
		if m := nginxFileHeader.FindStringSubmatch(strings.TrimSpace(line)); m != nil {
			file = m[1]
			files = append(files, file)
			ctx, words = nil, nil
			tok.Reset()
			continue
		}
		var quote rune
		for _, ch := range line {
			if quote != 0 {
				tok.WriteRune(ch)
				if ch == quote {
					quote = 0
				}
				continue
			}
			switch ch {
			case '"', '\'':
				quote = ch
				tok.WriteRune(ch)
			case '#':
				goto eol
			case ' ', '\t':
				flush()
			case ';':
				flush()
				if len(words) > 0 && nginxKeys[words[0]] {
					out = append(out, Directive{Name: words[0], Args: strings.Join(words[1:], " "), File: file, Context: strings.Join(ctx, " > ")})
				}
				words = nil
			case '{':
				flush()
				if len(words) > 0 {
					ctx = append(ctx, words[0])
				}
				words = nil
			case '}':
				flush()
				if len(ctx) > 0 {
					ctx = ctx[:len(ctx)-1]
				}
				words = nil
			default:
				tok.WriteRune(ch)
			}
		}
	eol:
		flush()
	}
	return out, files
}

func nginxBinary(c Config) string {
	if c.Binary != "" {
		return c.Binary
	}
	if runtime.GOOS == "windows" {
		out, _ := PowerShell(20*time.Second, nil, "Get-Process nginx -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Path")
		if p := strings.TrimSpace(out); p != "" {
			return p
		}
		return FirstExisting(`C:\nginx\nginx.exe`)
	}
	return Which("nginx", "/usr/sbin/nginx", "/usr/local/nginx/sbin/nginx", "/usr/local/sbin/nginx")
}

func nginxCollect(c Config) (*Report, error) {
	r := &Report{Product: "nginx", Props: map[string]any{"engine": "nginx", "host": "localhost"}}
	bin := nginxBinary(c)
	if bin == "" {
		r.Props["instance"] = Section(nil, errNotFound("nginx binary"))
		return r, nil
	}
	var pre []string
	if runtime.GOOS == "windows" { // nginx for Windows resolves conf/ relative to its prefix
		pre = []string{"-p", filepath.Dir(bin) + `\`}
	}
	vOut, _ := Combined(20*time.Second, bin, append(pre, "-V")...)
	r.Version = FirstVersion(firstLine(vOut))
	args := append(pre, "-T")
	if c.Conf != "" {
		args = append(args, "-c", c.Conf)
	}
	dump, derr := Combined(60*time.Second, bin, args...)
	ds, files := ParseNginxDump(dump)
	last, listen, indexes := lastValues(ds)
	r.ConfigPaths = files
	r.Ports = listenPorts(listen)
	r.Props["version"] = r.Version
	if len(r.Ports) > 0 {
		r.Props["port"] = r.Ports[0]
	}
	var configure, openssl string
	for _, l := range strings.Split(vOut, "\n") {
		if strings.HasPrefix(l, "configure arguments:") {
			configure = strings.TrimSpace(strings.TrimPrefix(l, "configure arguments:"))
		}
		if strings.HasPrefix(l, "built with") {
			openssl = strings.TrimSpace(l)
		}
	}
	r.Props["instance"] = Section(map[string]any{"version": r.Version, "binary": bin, "built_with": openssl,
		"config_files": len(files), "configure_arguments": configure}, nil)
	r.Props["modules"] = Section(NginxModules(configure, ds), nil)
	if derr != nil || len(files) == 0 {
		if derr == nil {
			derr = errNotFound("nginx -T config dump (" + firstLine(dump) + ")")
		}
		r.Props["settings"] = Section(nil, derr)
		return r, nil
	}
	r.Props["settings"] = Section(last, nil)
	r.Props["tls"] = Section(pick(last, "ssl_protocols", "ssl_ciphers", "ssl_prefer_server_ciphers", "ssl_session_tickets", "ssl_stapling", "ssl_stapling_verify", "ssl_dhparam"), nil)
	r.Props["logging"] = Section(only(ds, "access_log", "error_log"), nil)
	r.Props["listen"] = Section(only(ds, "listen"), nil)
	r.Props["directory_listing"] = Section(indexes, nil)
	r.Props["headers"] = Section(only(ds, "add_header", "proxy_hide_header"), nil)
	r.Props["limits"] = Section(only(ds, "client_max_body_size", "client_body_timeout", "client_header_timeout", "keepalive_timeout",
		"send_timeout", "large_client_header_buffers", "limit_req_zone", "limit_conn_zone", "limit_req", "limit_conn"), nil)
	return r, nil
}

var nginxBuiltIn = regexp.MustCompile(`--with-([a-z0-9_]+_module|stream|mail)(?:\s|$)`)

// NginxModules: modules compiled in (configure --with-*_module, stream, mail) plus load_module lines.
func NginxModules(configure string, ds []Directive) []string {
	mods := []string{}
	for _, m := range nginxBuiltIn.FindAllStringSubmatch(configure, -1) {
		mods = append(mods, m[1]+" (built in)")
	}
	for _, d := range ds {
		if d.Name == "load_module" {
			mods = append(mods, strings.Trim(d.Args, `"';`)+" (loaded)")
		}
	}
	return mods
}

// ── small helpers ───────────────────────────────────────────────────────────────

type notFound string

func (n notFound) Error() string    { return string(n) + " not found: no such file on this host" }
func errNotFound(what string) error { return notFound(what) }

func firstLine(s string) string {
	if i := strings.IndexByte(s, '\n'); i >= 0 {
		return strings.TrimSpace(s[:i])
	}
	return strings.TrimSpace(s)
}

func pick(m map[string]string, keys ...string) map[string]string {
	out := map[string]string{}
	for _, k := range keys {
		if v, ok := m[k]; ok {
			out[k] = v
		}
	}
	return out
}

func only(ds []Directive, names ...string) []Directive {
	out := []Directive{}
	for _, d := range ds {
		for _, n := range names {
			if strings.EqualFold(d.Name, n) {
				out = append(out, d)
			}
		}
	}
	return out
}
