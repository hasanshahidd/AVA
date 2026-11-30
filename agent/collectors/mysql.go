package collectors

import (
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"
)

func init() {
	register(&Collector{Key: "mysql", Name: "MySQL", Kind: "database",
		OS: []string{"linux", "windows"}, Collect: myCollect, Query: myQuery})
	register(&Collector{Key: "mariadb", Name: "MariaDB", Kind: "database",
		OS: []string{"linux", "windows"}, Collect: myCollect, Query: myQuery})
}

// myVariableNames: CIS MySQL / MariaDB themes (file access, logging, passwords, TLS, exposure).
var myVariableNames = []string{
	"version", "version_comment", "port", "bind_address", "skip_networking", "socket", "datadir",
	"local_infile", "have_symlink", "secure_file_priv", "sql_mode", "log_error", "log_error_verbosity",
	"general_log", "slow_query_log", "log_bin", "log_raw", "default_password_lifetime", "password_history",
	"password_reuse_interval", "require_secure_transport", "tls_version", "have_ssl", "ssl_cert", "ssl_ca",
	"automatic_sp_privileges", "old_passwords", "secure_auth", "validate_password.length",
	"validate_password.policy", "audit_log_file", "audit_log_policy", "max_connect_errors",
}

// myMariaUsersSQL: MariaDB's mysql.user view has no account_locked column; JSON_VALUE gives 1 (or true) when locked.
// Verified on MariaDB 12.3.2 with a SELECT-only login (ACCOUNT LOCK user -> Y).
const myMariaUsersSQL = "SELECT u.user, u.host, u.plugin, IF(JSON_VALUE(g.priv,'$.account_locked') IN ('1','true'),'Y','N'), " +
	"u.password_expired, u.ssl_type FROM mysql.user u LEFT JOIN mysql.global_priv g ON g.user = u.user AND g.host = u.host " +
	"ORDER BY u.user, u.host"

func myClient(c Config) string {
	if c.Binary != "" {
		return c.Binary
	}
	var cands []string
	for _, g := range []string{`C:\Program Files\MySQL\MySQL Server *\bin\mysql.exe`, `C:\Program Files\MariaDB *\bin\mysql.exe`} {
		m, _ := filepath.Glob(g)
		cands = append(cands, m...)
	}
	sort.Sort(sort.Reverse(sort.StringSlice(cands)))
	cands = append([]string{"/usr/bin/mysql", "/usr/bin/mariadb", "/usr/local/mysql/bin/mysql"}, cands...)
	return Which("mysql", cands...)
}

// myDefaultsFile writes the local login to a 0600 temp option file, so the
// password is never on the command line (the CIS rules check for exactly that).
func myDefaultsFile(c Config) (string, func(), error) {
	f, err := os.CreateTemp("", "caiva-my-*.cnf")
	if err != nil {
		return "", func() {}, err
	}
	host := c.Host
	if host == "" {
		host = "127.0.0.1"
	}
	body := "[client]\nuser=" + c.User + "\npassword=\"" + strings.ReplaceAll(c.Password, `"`, `\"`) + "\"\nhost=" + host + "\n"
	if c.Port > 0 {
		body += "port=" + itoa(c.Port) + "\n"
	}
	_, werr := f.WriteString(body)
	f.Close()
	_ = os.Chmod(f.Name(), 0o600)
	done := func() { _ = os.Remove(f.Name()) }
	if werr != nil {
		done()
		return "", func() {}, werr
	}
	return f.Name(), done, nil
}

// myParse splits `mysql --batch --skip-column-names --raw` output.
func myParse(out string) [][]string {
	out = strings.Trim(out, "\r\n")
	if out == "" {
		return nil
	}
	var rows [][]string
	for _, l := range strings.Split(out, "\n") {
		rows = append(rows, strings.Split(strings.TrimRight(l, "\r"), "\t"))
	}
	return rows
}

// myQuery runs ONE read-only statement inside a READ ONLY transaction that is
// rolled back. Auth: local login file, else (root on Linux) the socket login
// root already has (auth_socket / unix_socket or /root/.my.cnf).
func myQuery(c Config, sql string) ([][]string, error) {
	if err := ReadOnlySQL(sql); err != nil {
		return nil, err
	}
	cli := myClient(c)
	if cli == "" {
		return nil, errors.New("mysql client not found (set \"binary\" in local.json)")
	}
	var args []string
	if c.User != "" {
		p, done, err := myDefaultsFile(c)
		if err != nil {
			return nil, err
		}
		defer done()
		args = append(args, "--defaults-extra-file="+p)
	} else if runtime.GOOS == "windows" {
		return nil, errors.New("no local login: add user/password to the agent's local.json (it never leaves this server)")
	}
	if c.Database != "" {
		args = append(args, "--database="+c.Database)
	}
	stmt := strings.TrimRight(strings.TrimSpace(sql), "; \t\r\n")
	args = append(args, "--batch", "--skip-column-names", "--raw", "--connect-timeout=10",
		"-e", "START TRANSACTION READ ONLY; "+stmt+"; ROLLBACK;")
	out, err := Exec(60*time.Second, nil, cli, args...)
	if err != nil {
		return nil, err
	}
	return myParse(out), nil
}

func myCollect(c Config) (*Report, error) {
	r := &Report{Product: "MySQL", Ports: ListeningPorts("mysqld", "mariadbd"), Props: map[string]any{"engine": "MySQL", "host": "localhost"}}
	rows, err := myQuery(c, "SHOW GLOBAL VARIABLES WHERE Variable_name IN ('"+strings.Join(myVariableNames, "','")+"')")
	vars := KV(rows)
	r.Props["connection"] = Section(map[string]any{"login": loginKind(c)}, err)
	r.Props["variables"] = Section(vars, err)
	r.Version = FirstVersion(vars["version"])
	if strings.Contains(strings.ToLower(vars["version"]+" "+vars["version_comment"]), "mariadb") {
		r.Product = "MariaDB"
	}
	if r.Version == "" { // no login yet: the server binary still tells us the version
		for _, b := range []string{"mysqld", "mariadbd"} {
			if p := Which(b, "/usr/sbin/"+b); p != "" {
				if out, e := Combined(15*time.Second, p, "--version"); e == nil && out != "" {
					r.Version = FirstVersion(out)
					if strings.Contains(strings.ToLower(out), "mariadb") {
						r.Product = "MariaDB"
					}
					break
				}
			}
		}
	}
	r.Edition = vars["version_comment"]
	r.Props["engine"] = r.Product
	r.Props["version"] = r.Version
	if p := atoi(vars["port"]); p > 0 {
		r.Props["port"] = p
		if len(r.Ports) == 0 {
			r.Ports = []int{p}
		}
	}
	for _, f := range []string{"/etc/mysql/my.cnf", "/etc/my.cnf", "/etc/mysql/mysql.conf.d/mysqld.cnf", "/etc/mysql/mariadb.conf.d/50-server.cnf"} {
		if FirstExisting(f) != "" {
			r.ConfigPaths = append(r.ConfigPaths, f)
		}
	}
	if d := vars["datadir"]; d != "" && runtime.GOOS == "windows" {
		if p := FirstExisting(filepath.Join(filepath.Dir(strings.TrimRight(d, `\/`)), "my.ini"), filepath.Join(d, "my.ini")); p != "" {
			r.ConfigPaths = append(r.ConfigPaths, p)
		}
	}
	r.Props["instance"] = Section(map[string]any{
		"version": vars["version"], "edition": vars["version_comment"], "port": vars["port"], "bind_address": vars["bind_address"],
		"datadir": vars["datadir"], "require_secure_transport": vars["require_secure_transport"], "tls_version": vars["tls_version"],
		"config_files": strings.Join(r.ConfigPaths, ", "),
	}, err)
	rows, err = myQuery(c, "SELECT user, host, plugin, account_locked, password_expired, ssl_type FROM mysql.user ORDER BY user, host")
	if err != nil && strings.Contains(strings.ToLower(err.Error()), "account_locked") { // MariaDB: no such column
		// 10.4+ keeps the lock flag in mysql.global_priv; older MariaDB: lock state unknown
		rows, err = myQuery(c, myMariaUsersSQL)
		if err != nil {
			rows, err = myQuery(c, "SELECT user, host, plugin, '', password_expired, ssl_type FROM mysql.user ORDER BY user, host")
		}
	}
	r.Props["users"] = Section(Records(rows, "user", "host", "auth_plugin", "account_locked", "password_expired", "ssl_type"), err)
	rows, err = myQuery(c, "SELECT schema_name FROM information_schema.schemata ORDER BY schema_name")
	names := make([]string, 0, len(rows))
	for _, x := range rows {
		names = append(names, x[0])
	}
	r.Props["databases"] = Section(names, err)
	rows, err = myQuery(c, "SELECT plugin_name, plugin_status, plugin_type FROM information_schema.plugins WHERE plugin_type IN ('AUDIT','AUTHENTICATION') ORDER BY plugin_name")
	r.Props["plugins"] = Section(Records(rows, "name", "status", "type"), err)
	return r, nil
}
