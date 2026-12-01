package collectors

import (
	"errors"
	"os"
	"reflect"
	"strings"
	"testing"
)

func TestReadOnlySQL(t *testing.T) {
	ok := []string{
		"SELECT setting FROM pg_settings WHERE name = 'ssl'",
		"SELECT COUNT(*) FROM pg_catalog.pg_user WHERE usename = 'postgres';",
		"SHOW GLOBAL VARIABLES WHERE Variable_name IN ('port')",
		"SELECT name FROM sys.server_principals WHERE sid = 0x01;  \n",
	}
	for _, s := range ok {
		if err := ReadOnlySQL(s); err != nil {
			t.Errorf("want read-only, got %v for %q", err, s)
		}
	}
	bad := []string{"", "DROP TABLE x", "select 1; delete from t", "update t set a=1", "SET x = 1",
		"EXEC xp_cmdshell 'dir'", "GRANT ALL ON x TO y", "SELECT 1; SELECT 2"}
	for _, s := range bad {
		if ReadOnlySQL(s) == nil {
			t.Errorf("want rejected: %q", s)
		}
	}
}

func TestPgParse(t *testing.T) {
	out := "ssl\x1fon\x1elisten_addresses\x1f*\x1e\n"
	got := pgParse(out)
	want := [][]string{{"ssl", "on"}, {"listen_addresses", "*"}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v", got)
	}
	if pgParse("\n") != nil {
		t.Fatal("empty output must be no rows")
	}
	if kv := KV(got); kv["ssl"] != "on" {
		t.Fatal(kv)
	}
}

func TestPgServicePathAndClusters(t *testing.T) {
	b, d := pgParseServicePath(`"C:\Program Files\PostgreSQL\18\bin\pg_ctl.exe" runservice -N "postgresql-x64-18" -D "C:\Program Files\PostgreSQL\18\data" -w`)
	if !strings.HasSuffix(b, `18\bin`) || d != `C:\Program Files\PostgreSQL\18\data` {
		t.Fatalf("bin=%q data=%q", b, d)
	}
	p, dd, v := pgParseClusters("16 main 5432 down postgres /var/lib/postgresql/16/main /var/log/x\n18 main 5433 online postgres /var/lib/postgresql/18/main /var/log/y\n")
	if p != 5433 || dd != "/var/lib/postgresql/18/main" || v != "18" {
		t.Fatalf("%d %s %s", p, dd, v)
	}
}

func TestMyParseAndMSName(t *testing.T) {
	rows := myParse("port\t3306\r\nversion\t8.4.3\n")
	if len(rows) != 2 || rows[1][1] != "8.4.3" {
		t.Fatal(rows)
	}
	if MSProductName("16.0.4135.4") != "Microsoft SQL Server 2022" || MSProductName("15.0.2000.5") != "Microsoft SQL Server 2019" {
		t.Fatal("ms names")
	}
	if MSProductName("") != "Microsoft SQL Server" {
		t.Fatal("unknown version")
	}
}

func TestJSONRows(t *testing.T) {
	rows, err := JSONRows(`[["sa","SQL_LOGIN",null,true,1]]`)
	if err != nil || !reflect.DeepEqual(rows, [][]string{{"sa", "SQL_LOGIN", "", "True", "1"}}) {
		t.Fatal(rows, err)
	}
	rows, err = JSONRows(`["only"]`) // PowerShell unrolled a single one-cell row
	if err != nil || len(rows) != 1 || rows[0][0] != "only" {
		t.Fatal(rows, err)
	}
	rows, _ = JSONRows("[]")
	if len(rows) != 0 {
		t.Fatal(rows)
	}
}

func TestParseApache(t *testing.T) {
	dir := t.TempDir()
	must := func(p, s string) {
		if err := os.WriteFile(p, []byte(s), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	must(dir+"/main.conf", "ServerRoot \""+dir+"\"\n# comment\nServerTokens OS\nIncludeOptional sites/*.conf\nListen 80\n<IfModule ssl_module>\n  Listen 443 https\n</IfModule>\nTraceEnable \\\n  On\n")
	_ = os.Mkdir(dir+"/sites", 0o700)
	must(dir+"/sites/a.conf", "<Directory /var/www>\n Options Indexes FollowSymLinks\n</Directory>\nServerTokens Prod\nSSLProtocol all -SSLv3\n")
	ds, files := ParseApache(dir+"/main.conf", dir, ReadSmall)
	if len(files) != 2 {
		t.Fatalf("files %v", files)
	}
	last, listen, idx := lastValues(ds)
	if last["ServerTokens"] != "Prod" || last["TraceEnable"] != "On" || last["SSLProtocol"] != "all -SSLv3" {
		t.Fatalf("last %v", last)
	}
	if got := listenPorts(listen); !reflect.DeepEqual(got, []int{80, 443}) {
		t.Fatalf("ports %v", got)
	}
	if len(idx) != 1 || idx[0].Context != "Directory /var/www" {
		t.Fatalf("indexes %v", idx)
	}
}

func TestParseNginxDump(t *testing.T) {
	dump := `nginx: the configuration file /etc/nginx/nginx.conf syntax is ok
# configuration file /etc/nginx/nginx.conf:
user www-data;
http {
    server_tokens off; # hide version
    include /etc/nginx/sites-enabled/*;
    ssl_protocols TLSv1.2 TLSv1.3;
}
# configuration file /etc/nginx/sites-enabled/default:
server {
    listen 443 ssl http2;
    listen [::]:80 default_server;
    add_header X-Frame-Options "SAMEORIGIN; x" always;
    location /files { autoindex on; }
}
`
	ds, files := ParseNginxDump(dump)
	if len(files) != 2 {
		t.Fatalf("files %v", files)
	}
	last, listen, idx := lastValues(ds)
	if last["server_tokens"] != "off" || last["user"] != "www-data" || last["ssl_protocols"] != "TLSv1.2 TLSv1.3" {
		t.Fatalf("last %v", last)
	}
	if got := listenPorts(listen); !reflect.DeepEqual(got, []int{80, 443}) {
		t.Fatalf("ports %v from %v", got, listen)
	}
	if len(idx) != 1 || idx[0].Context != "server > location" {
		t.Fatalf("autoindex %v", idx)
	}
	h := only(ds, "add_header")
	if len(h) != 1 || h[0].Args != `X-Frame-Options "SAMEORIGIN; x" always` {
		t.Fatalf("quoted ; must not split: %v", h)
	}
}

func TestIISBindingPorts(t *testing.T) {
	got := IISBindingPorts([]map[string]any{{"bindings": "http *:80:, https *:443:www.bank.local"}, {"bindings": "http 10.0.0.5:8080:"}})
	if !reflect.DeepEqual(got, []int{80, 443, 8080}) {
		t.Fatal(got)
	}
}

func TestSectionAndRegistry(t *testing.T) {
	if s := Section(nil, errors.New(`FATAL: password authentication failed for user "x"`)); s["status"] != "permission_denied" {
		t.Fatal(s)
	}
	if s := Section(nil, errNotFound("nginx binary")); s["status"] != "not_supported" {
		t.Fatal(s)
	}
	if s := Section([]int{1}, nil); s["status"] != "discovered" {
		t.Fatal(s)
	}
	for _, k := range []string{"postgresql", "mysql", "mariadb", "mssql", "apache", "nginx", "iis"} {
		c := Get(k)
		if c == nil || c.Collect == nil {
			t.Fatalf("collector %s missing", k)
		}
		if (c.Kind == "database") != (c.Query != nil) {
			t.Fatalf("%s: databases (and only databases) answer SQL", k)
		}
	}
}

func TestAppSummary(t *testing.T) {
	s := &AppSpec{Key: "chrome", Name: "Google Chrome", Kind: "browser"}
	f := appFacts{
		Installs:    []map[string]any{{"name": "Google Chrome", "version": "131.0.6778.86", "publisher": "Google LLC", "install_path": `C:\Program Files\Google\Chrome\Application`}},
		Running:     []map[string]any{{"name": "chrome", "pid": 42}},
		Binary:      map[string]any{"path": `C:\x\chrome.exe`, "signature": "Valid", "signer": "CN=Google LLC"},
		UpdateTasks: []map[string]any{{"name": "GoogleUpdateTaskMachineUA", "state": "Ready"}},
		Policies:    map[string]string{`SOFTWARE\Policies\Google\Update\UpdateDefault`: "0"},
		Extensions:  []map[string]any{{"id": "abc"}},
	}
	sum := AppSummary(s, f)
	if sum["version"] != "131.0.6778.86" || sum["publisher"] != "Google LLC" || sum["running"] != true || sum["signed_by"] != "CN=Google LLC" {
		t.Fatal(sum)
	}
	if !strings.HasPrefix(sum["auto_update"].(string), "off by policy") {
		t.Fatalf("policy must win over the updater task: %v", sum["auto_update"])
	}
	if sum["extensions"] != 1 || sum["starts_at_boot"] != false {
		t.Fatal(sum)
	}
	f.Policies = nil
	f.Services = []map[string]any{{"name": "gupdate", "start_mode": "Auto"}}
	f.UpdateTasks = nil
	sum = AppSummary(s, f)
	if sum["auto_update"] != "on (gupdate service)" || sum["starts_at_boot"] != false {
		t.Fatal("an updater service is auto-update, not the app starting at boot:", sum)
	}
	f.Services = []map[string]any{{"name": "AnyDesk", "start_mode": "Auto"}}
	if sum = AppSummary(s, f); sum["starts_at_boot"] != true || sum["auto_update"] != "not detected" {
		t.Fatal(sum)
	}
	out := map[string]string{}
	flatten("policies.json", map[string]any{"policies": map[string]any{"DisableAppUpdate": true}}, out)
	if out["policies.json.policies.DisableAppUpdate"] != "true" {
		t.Fatal(out)
	}
}

// The MariaDB account-lock query must pass the agent's own read-only gate (it is run as-is).
func TestMariaUsersSQLIsReadOnly(t *testing.T) {
	if err := ReadOnlySQL(myMariaUsersSQL); err != nil {
		t.Fatal(err)
	}
}

func writeExt(t *testing.T, dir, manifest string, locales map[string]string) {
	t.Helper()
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dir+"/manifest.json", []byte(manifest), 0o644); err != nil {
		t.Fatal(err)
	}
	for loc, body := range locales {
		_ = os.MkdirAll(dir+"/_locales/"+loc, 0o755)
		if err := os.WriteFile(dir+"/_locales/"+loc+"/messages.json", []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
}

// Store extensions name themselves "__MSG_key__"; the readable name is in their own _locales.
func TestExtensionNameFromLocales(t *testing.T) {
	d := t.TempDir()
	writeExt(t, d+"/a", `{"name":"__MSG_appName__","default_locale":"fr"}`,
		map[string]string{"fr": string(rune(0xFEFF)) + `{"APPNAME":{"message":"Traducteur"}}`, "en": `{"appName":{"message":"Translator"}}`})
	writeExt(t, d+"/b", `{"name":"__MSG_extName__","default_locale":"de"}`, map[string]string{"en": `{"extName":{"message":"Google Docs Offline"}}`})
	writeExt(t, d+"/c", `{"name":"__MSG_missing__"}`, nil)
	for dir, want := range map[string]string{d + "/a": "Traducteur", d + "/b": "Google Docs Offline", d + "/c": "__MSG_missing__"} {
		raw := map[string]string{d + "/a": "__MSG_appName__", d + "/b": "__MSG_extName__", d + "/c": "__MSG_missing__"}[dir]
		if got := ExtensionName(dir, raw); got != want {
			t.Fatalf("%s: got %q want %q", dir, got, want)
		}
	}
	if got := ExtensionName(d+"/a", "Claude"); got != "Claude" {
		t.Fatal(got)
	}
}

// Non-extension folders (Chromium's "Temp") are dropped, the local path is never reported, .xpi entries stay.
func TestCleanExtensions(t *testing.T) {
	d := t.TempDir()
	writeExt(t, d+"/x", `{"name":"__MSG_n__"}`, map[string]string{"en": `{"n":{"message":"Docs"}}`})
	in := []map[string]any{
		{"id": "ghbmnnjooekpmoecnnnilnnbdlolhkhi", "name": "__MSG_n__", "version": "1.0", "dir": d + "/x"},
		{"id": "Temp", "name": "", "version": "", "dir": ""},
		{"id": "addon@example.org", "name": "", "version": ""},
	}
	out := CleanExtensions(in)
	if len(out) != 2 || out[0]["name"] != "Docs" || out[1]["id"] != "addon@example.org" {
		t.Fatalf("%v", out)
	}
	for _, e := range out {
		if _, ok := e["dir"]; ok {
			t.Fatalf("dir leaked: %v", e)
		}
	}
}

// A blank service query (Apache run from a zip, not a service) must not panic, and quoted paths keep their spaces.
func TestExePathAndListenPortsNeverPanic(t *testing.T) {
	cases := map[string]string{
		"": "", "  \r\n": "",
		`"C:\Program Files\Apache24\bin\httpd.exe" -k runservice`: `C:\Program Files\Apache24\bin\httpd.exe`,
		`C:\Apache24\bin\httpd.exe -k runservice`:                 `C:\Apache24\bin\httpd.exe`,
	}
	for in, want := range cases {
		if got := exePath(in); got != want {
			t.Fatalf("exePath(%q) = %q, want %q", in, got, want)
		}
	}
	if got := listenPorts([]string{"", "   ", "127.0.0.1:8089", "443 https"}); !reflect.DeepEqual(got, []int{443, 8089}) {
		t.Fatalf("listenPorts = %v", got)
	}
}

// nginx for Windows has no load_module lines: its modules are the ones compiled in.
func TestNginxModules(t *testing.T) {
	conf := "--with-cc=cl --with-debug --with-http_v2_module --with-http_realip_module --with-mail --with-stream --with-openssl=objs/lib/openssl"
	got := NginxModules(conf, []Directive{{Name: "load_module", Args: "modules/ngx_stream_geoip_module.so;"}, {Name: "listen", Args: "80"}})
	want := []string{"http_v2_module (built in)", "http_realip_module (built in)", "mail (built in)", "stream (built in)",
		"modules/ngx_stream_geoip_module.so (loaded)"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v", got)
	}
}

func TestIISHeadersDropsEmptyPlaceholder(t *testing.T) {
	if got := IISHeaders([]string{": ", "X-Frame-Options: DENY", ""}); !reflect.DeepEqual(got, []string{"X-Frame-Options: DENY"}) {
		t.Fatalf("%v", got)
	}
}
