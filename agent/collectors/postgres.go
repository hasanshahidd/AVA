package collectors

import (
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"time"
)

func init() {
	register(&Collector{Key: "postgresql", Name: "PostgreSQL", Kind: "database",
		OS: []string{"linux", "windows"}, Collect: pgCollect, Query: pgQuery})
}

// pgSettingNames are the CIS PostgreSQL themes: exposure, TLS, auth, logging, auditing.
var pgSettingNames = []string{
	"listen_addresses", "port", "ssl", "ssl_min_protocol_version", "ssl_max_protocol_version", "ssl_ciphers",
	"ssl_prefer_server_ciphers", "ssl_cert_file", "password_encryption", "authentication_timeout",
	"max_connections", "superuser_reserved_connections", "logging_collector", "log_destination",
	"log_directory", "log_filename", "log_file_mode", "log_rotation_age", "log_rotation_size",
	"log_truncate_on_rotation", "log_connections", "log_disconnections", "log_line_prefix", "log_statement",
	"log_min_messages", "log_min_error_statement", "log_error_verbosity", "log_hostname", "log_timezone",
	"log_replication_commands", "shared_preload_libraries", "data_directory", "config_file", "hba_file",
	"ident_file", "wal_level", "archive_mode", "row_security", "debug_print_parse", "debug_print_rewritten",
	"debug_print_plan", "debug_pretty_print", "idle_session_timeout", "statement_timeout",
}

type pgInstance struct {
	BinDir, DataDir, Conf string
	Port                  int
}

var pgDashD = regexp.MustCompile(`-D\s+"([^"]+)"|-D\s+(\S+)`)
var pgPortLine = regexp.MustCompile(`(?m)^\s*port\s*=\s*(\d+)`)

// pgParseServicePath reads a Windows service command line
// ("...\bin\pg_ctl.exe" runservice -N "x" -D "C:\...\data" -w) into bin + data dirs.
func pgParseServicePath(cmdline string) (binDir, dataDir string) {
	exe := cmdline
	if strings.HasPrefix(exe, `"`) {
		if i := strings.Index(exe[1:], `"`); i >= 0 {
			exe = exe[1 : i+1]
		}
	} else if i := strings.Index(exe, " "); i >= 0 {
		exe = exe[:i]
	}
	if i := strings.LastIndexAny(exe, `\/`); i > 0 { // Windows path, parsed on any OS
		binDir = exe[:i]
	}
	if m := pgDashD.FindStringSubmatch(cmdline); m != nil {
		dataDir = m[1]
		if dataDir == "" {
			dataDir = m[2]
		}
	}
	return
}

// pgParseClusters reads Debian `pg_lsclusters --no-header` (ver cluster port status owner datadir log).
func pgParseClusters(out string) (port int, dataDir, ver string) {
	for _, l := range strings.Split(out, "\n") {
		f := strings.Fields(l)
		if len(f) >= 6 && strings.HasPrefix(f[3], "online") {
			return atoi(f[2]), f[5], f[0]
		}
	}
	return 0, "", ""
}

func pgDiscover(c Config) pgInstance {
	var in pgInstance
	if runtime.GOOS == "windows" {
		out, _ := PowerShell(30*time.Second, nil,
			"Get-CimInstance Win32_Service | Where-Object { $_.PathName -match 'pg_ctl' -and $_.State -eq 'Running' } | ForEach-Object { $_.PathName }")
		if line := strings.TrimSpace(strings.Split(out, "\n")[0]); line != "" {
			in.BinDir, in.DataDir = pgParseServicePath(line)
		}
		if in.DataDir != "" {
			in.Conf = filepath.Join(in.DataDir, "postgresql.conf")
		}
	} else {
		if out, err := Exec(15*time.Second, nil, "pg_lsclusters", "--no-header"); err == nil {
			var ver string
			in.Port, in.DataDir, ver = pgParseClusters(out)
			if ver != "" {
				in.BinDir = "/usr/lib/postgresql/" + ver + "/bin"
				if m, _ := filepath.Glob("/etc/postgresql/" + ver + "/*/postgresql.conf"); len(m) > 0 {
					in.Conf = m[0]
				}
			}
		}
		if in.DataDir == "" {
			out, _ := Exec(15*time.Second, nil, "ps", "-eo", "args")
			for _, l := range strings.Split(out, "\n") {
				if strings.Contains(l, "postgres") && strings.Contains(l, "-D") && !strings.Contains(l, "postgres:") {
					in.BinDir = filepath.Dir(strings.Fields(l)[0])
					if m := pgDashD.FindStringSubmatch(l); m != nil {
						in.DataDir = m[1] + m[2]
					}
					break
				}
			}
		}
		if in.Conf == "" && in.DataDir != "" {
			in.Conf = filepath.Join(in.DataDir, "postgresql.conf")
		}
	}
	if c.Conf != "" {
		in.Conf = c.Conf
	}
	if in.Port == 0 && in.Conf != "" {
		if s, err := ReadSmall(in.Conf); err == nil {
			if m := pgPortLine.FindStringSubmatch(s); m != nil {
				in.Port = atoi(m[1])
			}
		}
	}
	if c.Port > 0 {
		in.Port = c.Port
	}
	if in.Port == 0 {
		if p := ListeningPorts("postgres"); len(p) > 0 {
			in.Port = p[0]
		} else {
			in.Port = 5432
		}
	}
	return in
}

func pgPsql(c Config, in pgInstance) string {
	if c.Binary != "" {
		return c.Binary
	}
	exe := "psql"
	if runtime.GOOS == "windows" {
		exe = "psql.exe"
	}
	if in.BinDir != "" {
		if p := FirstExisting(filepath.Join(in.BinDir, exe)); p != "" {
			return p
		}
	}
	cands, _ := filepath.Glob("/usr/lib/postgresql/*/bin/psql")
	more, _ := filepath.Glob(`C:\Program Files\PostgreSQL\*\bin\psql.exe`)
	cands = append(cands, more...)
	sort.Sort(sort.Reverse(sort.StringSlice(cands)))
	return Which("psql", cands...)
}

const pgFS, pgRS = "\x1f", "\x1e"

// pgParse splits psql -A -t output (fields \x1f, records \x1e) into rows.
func pgParse(out string) [][]string {
	out = strings.Trim(out, "\r\n"+pgRS)
	if out == "" {
		return nil
	}
	var rows [][]string
	for _, rec := range strings.Split(out, pgRS) {
		rows = append(rows, strings.Split(strings.Trim(rec, "\r\n"), pgFS))
	}
	return rows
}

var pgCache *pgInstance

func pgInst(c Config) pgInstance {
	if pgCache == nil {
		in := pgDiscover(c)
		pgCache = &in
	}
	return *pgCache
}

// pgQuery runs ONE read-only statement through the local psql. Auth: the local
// login file when present; else, as root on Linux, peer auth as the postgres OS
// user over the local socket. The session is forced read-only.
func pgQuery(c Config, sql string) ([][]string, error) {
	if err := ReadOnlySQL(sql); err != nil {
		return nil, err
	}
	in := pgInst(c)
	psql := pgPsql(c, in)
	if psql == "" {
		return nil, errors.New("psql not found (set \"binary\" in local.json)")
	}
	db := c.Database
	if db == "" {
		db = "postgres"
	}
	args := []string{"-X", "-A", "-t", "-q", "-w", "-F", pgFS, "-R", pgRS, "-v", "ON_ERROR_STOP=1", "-d", db, "-p", itoa(in.Port), "-c", sql}
	env := []string{"PGOPTIONS=-c default_transaction_read_only=on", "PGCONNECT_TIMEOUT=10", "PGAPPNAME=caiva-agent"}
	name := psql
	switch {
	case c.User != "":
		host := c.Host
		if host == "" {
			host = "127.0.0.1"
		}
		args = append([]string{"-h", host, "-U", c.User}, args...)
		if c.Password != "" {
			env = append(env, "PGPASSWORD="+c.Password)
		}
	case runtime.GOOS != "windows" && os.Geteuid() == 0:
		// Peer auth: run psql as the postgres OS user on the local socket.
		name = "runuser"
		args = append([]string{"-u", "postgres", "--", psql}, args...)
	default:
		args = append([]string{"-h", "127.0.0.1", "-U", "postgres"}, args...)
	}
	out, err := Exec(60*time.Second, env, name, args...)
	if err != nil {
		if strings.Contains(err.Error(), "no password supplied") {
			return nil, errors.New("no local login: add user/password to the agent's local.json (it never leaves this server)")
		}
		return nil, err
	}
	return pgParse(out), nil
}

func itoa(n int) string {
	if n == 0 {
		return "0"
	}
	s := ""
	neg := n < 0
	if neg {
		n = -n
	}
	for n > 0 {
		s = string(rune('0'+n%10)) + s
		n /= 10
	}
	if neg {
		s = "-" + s
	}
	return s
}

func pgCollect(c Config) (*Report, error) {
	in := pgInst(c)
	r := &Report{Product: "PostgreSQL", Ports: ListeningPorts("postgres"), Props: map[string]any{"engine": "PostgreSQL", "host": "localhost", "port": in.Port}}
	if len(r.Ports) == 0 {
		r.Ports = []int{in.Port}
	}
	// Version from the server binary first: works even before a DB login exists.
	exe := "postgres"
	if runtime.GOOS == "windows" {
		exe = "postgres.exe"
	}
	if p := FirstExisting(filepath.Join(in.BinDir, exe)); p != "" {
		if out, err := Combined(15*time.Second, p, "--version"); err == nil {
			r.Version = FirstVersion(out)
		}
	}
	vrows, verr := pgQuery(c, "SELECT current_setting('server_version'), version()")
	if verr == nil && len(vrows) > 0 && len(vrows[0]) >= 2 {
		r.Version = FirstVersion(vrows[0][0])
		r.Edition = vrows[0][1]
	}
	r.Props["version"] = r.Version
	r.Props["connection"] = Section(map[string]any{"login": loginKind(c), "port": in.Port}, verr)
	set := map[string]string{}
	srows, serr := pgQuery(c, "SELECT name, setting FROM pg_settings WHERE name IN ('"+strings.Join(pgSettingNames, "','")+"') ORDER BY name")
	if serr == nil {
		set = KV(srows)
	}
	r.Props["settings"] = Section(set, serr)
	for _, k := range []string{"config_file", "hba_file", "ident_file"} {
		if v := set[k]; v != "" {
			r.ConfigPaths = append(r.ConfigPaths, v)
		}
	}
	if len(r.ConfigPaths) == 0 && in.Conf != "" {
		r.ConfigPaths = []string{in.Conf}
	}
	dataDir := set["data_directory"]
	if dataDir == "" {
		dataDir = in.DataDir
	}
	r.Props["instance"] = Section(map[string]any{
		"version": r.Version, "build": r.Edition, "port": in.Port, "data_directory": dataDir,
		"config_files": strings.Join(r.ConfigPaths, ", "), "listen_addresses": set["listen_addresses"],
		"ssl": set["ssl"], "password_encryption": set["password_encryption"],
	}, nil)
	rows, err := pgQuery(c, "SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, COALESCE(rolvaliduntil::text,''), rolconnlimit FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY rolname")
	r.Props["roles"] = Section(Records(rows, "name", "login", "superuser", "createrole", "createdb", "replication", "bypassrls", "valid_until", "connection_limit"), err)
	rows, err = pgQuery(c, "SELECT datname, pg_catalog.pg_get_userbyid(datdba), pg_encoding_to_char(encoding), datallowconn FROM pg_database WHERE NOT datistemplate ORDER BY datname")
	r.Props["databases"] = Section(Records(rows, "name", "owner", "encoding", "allow_connections"), err)
	rows, err = pgQuery(c, "SELECT extname, extversion FROM pg_extension ORDER BY extname")
	r.Props["extensions"] = Section(Records(rows, "name", "version"), err)
	rows, err = pgQuery(c, "SELECT line_number, type, array_to_string(database, ','), array_to_string(user_name, ','), COALESCE(address,''), auth_method FROM pg_hba_file_rules ORDER BY line_number")
	r.Props["hba_rules"] = Section(Records(rows, "line", "type", "database", "user", "address", "auth_method"), err)
	return r, nil
}

func loginKind(c Config) string {
	if c.User != "" {
		return "local login file (" + c.User + ")"
	}
	if runtime.GOOS == "windows" {
		return "none configured"
	}
	return "peer (OS user)"
}
