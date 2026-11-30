package collectors

import (
	"encoding/json"
	"errors"
	"runtime"
	"strings"
	"time"
)

func init() {
	register(&Collector{Key: "mssql", Name: "Microsoft SQL Server", Kind: "database",
		OS: []string{"windows", "linux"}, Collect: msCollect, Query: msQuery})
}

// msYear maps the major ProductVersion to the marketing name the CIS benchmarks use.
var msYear = map[string]string{"17": "2025", "16": "2022", "15": "2019", "14": "2017", "13": "2016", "12": "2014", "11": "2012", "10": "2008 R2"}

// MSProductName: "16.0.4135.4" -> "Microsoft SQL Server 2022".
func MSProductName(version string) string {
	if y, ok := msYear[strings.SplitN(version, ".", 2)[0]]; ok {
		return "Microsoft SQL Server " + y
	}
	return "Microsoft SQL Server"
}

// msRegistryPS reads every local instance from the registry (no login needed).
const msRegistryPS = `$ErrorActionPreference='SilentlyContinue'
$base='HKLM:\SOFTWARE\Microsoft\Microsoft SQL Server'
$names=Get-ItemProperty "$base\Instance Names\SQL"
$out=@()
if($names){ foreach($p in $names.PSObject.Properties){ if($p.Name -like 'PS*'){continue}
 $id=$p.Value; $setup=Get-ItemProperty "$base\$id\Setup"; $net=Get-ItemProperty "$base\$id\MSSQLServer\SuperSocketNetLib"
 $ipall=Get-ItemProperty "$base\$id\MSSQLServer\SuperSocketNetLib\Tcp\IPAll"
 $out+=[pscustomobject]@{name=$p.Name; id=$id; version=[string]$setup.Version; edition=[string]$setup.Edition; patch=[string]$setup.PatchLevel;
  force_encryption=[string]$net.ForceEncryption; tcp_port=[string]$ipall.TcpPort; tcp_dynamic_ports=[string]$ipall.TcpDynamicPorts; sql_path=[string]$setup.SQLPath} } }
ConvertTo-Json -InputObject @($out) -Compress`

// msQueryPS runs CAIVA_SQL on CAIVA_CS inside a transaction that is always rolled back.
const msQueryPS = `$ErrorActionPreference='Stop'
$cn=New-Object System.Data.SqlClient.SqlConnection $env:CAIVA_CS
$cn.Open(); $tx=$cn.BeginTransaction(); $rows=New-Object System.Collections.ArrayList
try { $cmd=$cn.CreateCommand(); $cmd.Transaction=$tx; $cmd.CommandText=$env:CAIVA_SQL; $cmd.CommandTimeout=60
 $rd=$cmd.ExecuteReader()
 while($rd.Read()){ $r=@(); for($i=0;$i -lt $rd.FieldCount;$i++){ $v=$rd.GetValue($i)
  if($v -is [DBNull]){$v=$null} elseif($v -is [byte[]]){$v='0x'+([BitConverter]::ToString($v) -replace '-','')} else {$v=[string]$v}; $r+=,$v }
  [void]$rows.Add($r) }
 $rd.Close() } finally { try{$tx.Rollback()}catch{}; $cn.Close() }
ConvertTo-Json -InputObject @($rows) -Compress -Depth 4`

type msInstance struct {
	Name            string `json:"name"`
	ID              string `json:"id"`
	Version         string `json:"version"`
	Edition         string `json:"edition"`
	Patch           string `json:"patch"`
	ForceEncryption string `json:"force_encryption"`
	TCPPort         string `json:"tcp_port"`
	TCPDynamicPorts string `json:"tcp_dynamic_ports"`
}

func msInstances() []msInstance {
	if runtime.GOOS != "windows" {
		return nil
	}
	out, _ := PowerShell(30*time.Second, nil, msRegistryPS)
	var list []msInstance
	if json.Unmarshal([]byte(strings.TrimSpace(out)), &list) != nil {
		var one msInstance
		if json.Unmarshal([]byte(strings.TrimSpace(out)), &one) == nil && one.Name != "" {
			list = []msInstance{one}
		}
	}
	return list
}

// msServer picks the connection target: config host[,port] / named instance / default.
func msServer(c Config, inst []msInstance) string {
	host := c.Host
	if host == "" {
		host = "localhost"
	}
	if c.Port > 0 {
		return host + "," + itoa(c.Port)
	}
	name := c.Instance
	if name == "" && len(inst) > 0 {
		name = inst[0].Name
	}
	if name == "" || strings.EqualFold(name, "MSSQLSERVER") {
		return host
	}
	return host + `\` + name
}

func msQuery(c Config, sql string) ([][]string, error) {
	if err := ReadOnlySQL(sql); err != nil {
		return nil, err
	}
	server := msServer(c, msInstancesCached())
	if runtime.GOOS == "windows" {
		cs := "Server=" + server + ";Database=" + firstNonEmpty(c.Database, "master") +
			";Connect Timeout=10;Application Name=caiva-agent;ApplicationIntent=ReadOnly;"
		if c.User != "" {
			cs += "User ID=" + c.User + ";Password=" + c.Password + ";"
		} else {
			cs += "Integrated Security=SSPI;" // the agent's own Windows identity (LocalSystem)
		}
		out, err := PowerShell(90*time.Second, []string{"CAIVA_CS=" + cs, "CAIVA_SQL=" + sql}, msQueryPS)
		if err != nil {
			return nil, err
		}
		return JSONRows(out)
	}
	// Linux SQL Server: sqlcmd with the local login file (SQL auth).
	if c.User == "" {
		return nil, errors.New("no local login: add user/password to the agent's local.json (it never leaves this server)")
	}
	cli := firstNonEmpty(c.Binary, Which("sqlcmd", "/opt/mssql-tools18/bin/sqlcmd", "/opt/mssql-tools/bin/sqlcmd"))
	if cli == "" {
		return nil, errors.New("sqlcmd not found (install mssql-tools18 or set \"binary\" in local.json)")
	}
	stmt := strings.TrimRight(strings.TrimSpace(sql), "; \t\r\n")
	out, err := Exec(90*time.Second, []string{"SQLCMDPASSWORD=" + c.Password}, cli,
		"-S", server, "-U", c.User, "-d", firstNonEmpty(c.Database, "master"), "-C", "-b",
		"-h", "-1", "-W", "-s", "\x1f", "-Q", "SET NOCOUNT ON; BEGIN TRAN; "+stmt+"; ROLLBACK;")
	if err != nil {
		return nil, err
	}
	var rows [][]string
	for _, l := range strings.Split(strings.TrimSpace(out), "\n") {
		if l = strings.TrimRight(l, "\r"); l != "" {
			rows = append(rows, strings.Split(l, "\x1f"))
		}
	}
	return rows, nil
}

var msInstCache []msInstance
var msInstLoaded bool

func msInstancesCached() []msInstance {
	if !msInstLoaded {
		msInstCache, msInstLoaded = msInstances(), true
	}
	return msInstCache
}

func firstNonEmpty(v ...string) string {
	for _, s := range v {
		if s != "" {
			return s
		}
	}
	return ""
}

var msConfigNames = []string{"Ad Hoc Distributed Queries", "clr enabled", "clr strict security", "cross db ownership chaining",
	"Database Mail XPs", "Ole Automation Procedures", "remote access", "remote admin connections",
	"scan for startup procs", "default trace enabled", "xp_cmdshell", "contained database authentication", "external scripts enabled"}

func msCollect(c Config) (*Report, error) {
	inst := msInstancesCached()
	r := &Report{Props: map[string]any{"engine": "SQL Server", "host": "localhost"}}
	if len(inst) > 0 {
		i := inst[0]
		r.Version, r.Edition = i.Version, i.Edition
		if i.Patch != "" {
			r.Version = i.Patch
		}
		if p := atoi(i.TCPPort); p > 0 {
			r.Ports = append(r.Ports, p)
		}
		r.Props["network"] = Section(map[string]any{"instance": i.Name, "force_encryption": i.ForceEncryption,
			"tcp_port": i.TCPPort, "tcp_dynamic_ports": i.TCPDynamicPorts}, nil)
	}
	if lp := ListeningPorts("sqlservr"); len(lp) > 0 {
		r.Ports = lp
	}
	rows, err := msQuery(c, "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)), CAST(SERVERPROPERTY('Edition') AS nvarchar(128)), "+
		"CAST(SERVERPROPERTY('ProductLevel') AS nvarchar(32)), CAST(SERVERPROPERTY('ProductUpdateLevel') AS nvarchar(32)), "+
		"CAST(SERVERPROPERTY('IsIntegratedSecurityOnly') AS int), CAST(SERVERPROPERTY('IsClustered') AS int), CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128))")
	r.Props["connection"] = Section(map[string]any{"login": msLogin(c), "server": msServer(c, inst)}, err)
	if err == nil && len(rows) > 0 && len(rows[0]) >= 7 {
		x := rows[0]
		r.Version, r.Edition = x[0], x[1]
		r.Props["instance"] = Section(map[string]any{"version": x[0], "edition": x[1], "product_level": x[2], "update_level": x[3],
			"windows_auth_only": x[4] == "1", "clustered": x[5] == "1", "instance_name": firstNonEmpty(x[6], "MSSQLSERVER")}, nil)
	} else {
		r.Props["instance"] = Section(nil, err)
	}
	r.Product = MSProductName(r.Version)
	r.Props["version"] = r.Version
	r.Props["edition"] = r.Edition
	if len(r.Ports) > 0 {
		r.Props["port"] = r.Ports[0]
	}
	rows, err = msQuery(c, "SELECT name, CAST(value_in_use AS int) FROM sys.configurations WHERE name IN ('"+strings.Join(msConfigNames, "','")+"') ORDER BY name")
	r.Props["configuration"] = Section(KV(rows), err)
	rows, err = msQuery(c, "SELECT p.name, p.type_desc, p.is_disabled, COALESCE(CAST(l.is_policy_checked AS int),-1), COALESCE(CAST(l.is_expiration_checked AS int),-1) "+
		"FROM sys.server_principals p LEFT JOIN sys.sql_logins l ON l.principal_id = p.principal_id WHERE p.type IN ('S','U','G') ORDER BY p.name")
	r.Props["logins"] = Section(Records(rows, "name", "type", "disabled", "password_policy", "password_expiration"), err)
	rows, err = msQuery(c, "SELECT name, state_desc, recovery_model_desc, is_trustworthy_on, is_encrypted FROM sys.databases ORDER BY name")
	r.Props["databases"] = Section(Records(rows, "name", "state", "recovery_model", "trustworthy", "encrypted"), err)
	rows, err = msQuery(c, "SELECT name, type_desc, is_state_enabled FROM sys.server_audits ORDER BY name")
	r.Props["audits"] = Section(Records(rows, "name", "type", "enabled"), err)
	return r, nil
}

func msLogin(c Config) string {
	if c.User != "" {
		return "local login file (" + c.User + ")"
	}
	if runtime.GOOS == "windows" {
		return "Windows authentication (agent service account)"
	}
	return "none configured"
}
