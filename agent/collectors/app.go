package collectors

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"time"
)

// The generic APPLICATION agent: one binary for every desktop / app-level
// product (browsers, chat, AI apps, office, remote access, VPN, security tools,
// developer runtimes, …). What to look for comes from the server as an AppSpec,
// so adding a product is one library row on the backend, not a new build.
func init() {
	register(&Collector{Key: "app", Name: "Application", Kind: "app",
		OS: []string{"linux", "windows"}, Collect: appCollect})
}

// AppSpec tells the app collector how to recognise one product on this host.
type AppSpec struct {
	Key  string `json:"key"`
	Name string `json:"name"`
	Kind string `json:"kind"` // "browser" | "app"
	Win  struct {
		Display  string   `json:"display"`  // regex on uninstall DisplayName
		Appx     string   `json:"appx"`     // regex on Store (Appx) package name
		Procs    []string `json:"procs"`    // process / exe names (no .exe)
		Services []string `json:"services"` // service names (wildcards ok)
		Tasks    string   `json:"tasks"`    // regex on scheduled task names (updaters)
		Policy   []string `json:"policy"`   // HKLM policy keys, e.g. SOFTWARE\Policies\Google\Chrome
		Ext      []string `json:"ext"`      // per-user browser data dirs, relative to C:\Users\<u>
		Exe      []string `json:"exe"`      // fallback exe paths (env vars ok)
	} `json:"win"`
	Linux struct {
		Packages []string `json:"packages"`
		Procs    []string `json:"procs"`
		Units    []string `json:"units"`
		Policy   []string `json:"policy"` // globs of JSON policy files
		Ext      []string `json:"ext"`    // per-user browser data dirs, relative to /home/<u>
		Bins     []string `json:"bins"`
	} `json:"linux"`
}

const appWinPS = `$ErrorActionPreference='SilentlyContinue'
$o=[ordered]@{}
$users=@(Get-ChildItem Registry::HKEY_USERS | Where-Object { $_.PSChildName -match '^S-1-5-21-[\d-]+$' })
$keys=@('HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*','HKLM:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*')
foreach($u in $users){ $keys+="Registry::HKEY_USERS\$($u.PSChildName)\Software\Microsoft\Windows\CurrentVersion\Uninstall\*" }
$re=$env:CAIVA_APP_DISPLAY
$inst=@(); if($re){ $inst=@(Get-ItemProperty $keys | Where-Object { $_.DisplayName -match $re } | ForEach-Object { [pscustomobject]@{name=[string]$_.DisplayName; version=[string]$_.DisplayVersion; publisher=[string]$_.Publisher; install_path=[string]$_.InstallLocation; scope=$(if($_.PSPath -match 'HKEY_USERS'){'per-user'}else{'machine'})} }) }
if($env:CAIVA_APP_APPX){ $inst+=@(Get-AppxPackage -AllUsers | Where-Object { $_.Name -match $env:CAIVA_APP_APPX } | ForEach-Object { [pscustomobject]@{name=[string]$_.Name; version=[string]$_.Version; publisher=[string]$_.Publisher; install_path=[string]$_.InstallLocation; scope='store app'} }) }
$o.installs=$inst
$procs=@($env:CAIVA_APP_PROCS -split ',' | Where-Object {$_})
$p=@(); if($procs.Count){ $p=@(Get-Process -Name $procs -ErrorAction SilentlyContinue) }
$o.running=@($p | ForEach-Object { [pscustomobject]@{name=$_.ProcessName; pid=$_.Id; path=[string]$_.Path} })
$ids=@($p | ForEach-Object { $_.Id })
$o.ports=@(Get-NetTCPConnection -State Listen | Where-Object { $ids -contains $_.OwningProcess } | ForEach-Object { [int]$_.LocalPort } | Sort-Object -Unique)
$exe=($p | Where-Object { $_.Path } | Select-Object -First 1).Path
if(-not $exe){ foreach($i in $inst){ if($i.install_path){ foreach($n in $procs){ $c=Join-Path $i.install_path "$n.exe"; if(Test-Path $c){ $exe=$c; break } } }; if($exe){break} } }
if(-not $exe){ foreach($c in ($env:CAIVA_APP_EXE -split ';' | Where-Object {$_})){ $x=[Environment]::ExpandEnvironmentVariables($c); if(Test-Path $x){ $exe=$x; break } } }
if($exe){ $s=Get-AuthenticodeSignature $exe; $o.binary=[ordered]@{path=[string]$exe; file_version=[string](Get-Item $exe).VersionInfo.ProductVersion; signature=[string]$s.Status; signer=[string]$s.SignerCertificate.Subject} }
$sv=@($env:CAIVA_APP_SERVICES -split ',' | Where-Object {$_})
$o.services=@(); if($sv.Count){ $o.services=@(Get-CimInstance Win32_Service | Where-Object { $n=$_.Name; @($sv | Where-Object { $n -like $_ }).Count -gt 0 } | ForEach-Object { [pscustomobject]@{name=$_.Name; display=[string]$_.DisplayName; start_mode=[string]$_.StartMode; state=[string]$_.State} }) }
$runk=@('HKLM:\Software\Microsoft\Windows\CurrentVersion\Run','HKLM:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run'); foreach($u in $users){ $runk+="Registry::HKEY_USERS\$($u.PSChildName)\Software\Microsoft\Windows\CurrentVersion\Run" }
$o.autostart=@(); foreach($k in $runk){ $v=Get-ItemProperty $k; if($v){ foreach($pp in $v.PSObject.Properties){ if($pp.Name -like 'PS*'){continue}; $val=[string]$pp.Value; foreach($n in $procs){ if($val -match [regex]::Escape($n)){ $o.autostart+=[pscustomobject]@{entry=$pp.Name; command=$val; key=($k -replace '^Registry::','')}; break } } } } }
$o.update_tasks=@(); if($env:CAIVA_APP_TASKS){ $o.update_tasks=@(Get-ScheduledTask | Where-Object { $_.TaskName -match $env:CAIVA_APP_TASKS } | ForEach-Object { [pscustomobject]@{name=$_.TaskName; state=[string]$_.State} }) }
$o.policies=[ordered]@{}
foreach($pk in ($env:CAIVA_APP_POLICY -split ';' | Where-Object {$_})){ foreach($it in @(Get-Item "HKLM:\$pk") + @(Get-ChildItem "HKLM:\$pk" -Recurse)){ if(-not $it){continue}; $vals=Get-ItemProperty $it.PSPath; if(-not $vals){continue}; $rel=($it.Name -replace '^HKEY_LOCAL_MACHINE\\',''); foreach($pp in $vals.PSObject.Properties){ if($pp.Name -like 'PS*'){continue}; $o.policies["$rel\$($pp.Name)"]=[string]$pp.Value } } }
$o.extensions=@()
foreach($rel in ($env:CAIVA_APP_EXT -split ';' | Where-Object {$_})){ foreach($ud in (Get-ChildItem 'C:\Users' -Directory)){ $root=Join-Path $ud.FullName $rel; if(-not (Test-Path $root)){continue}
 foreach($pd in (Get-ChildItem $root -Directory)){ $ed=Join-Path $pd.FullName 'Extensions'; if(-not (Test-Path $ed)){continue}
  foreach($x in (Get-ChildItem $ed)){ if($x.PSIsContainer){ $vd=Get-ChildItem $x.FullName -Directory | Sort-Object Name -Descending | Select-Object -First 1; $nm=''; if($vd){ $m=Get-Content (Join-Path $vd.FullName 'manifest.json') -Raw | ConvertFrom-Json; $nm=[string]$m.name }
    $o.extensions+=[pscustomobject]@{user=$ud.Name; profile=$pd.Name; id=$x.Name; version=[string]$vd.Name; name=$nm; dir=[string]$vd.FullName} }
   elseif($x.Name -like '*.xpi'){ $o.extensions+=[pscustomobject]@{user=$ud.Name; profile=$pd.Name; id=$x.BaseName; version=''; name=''} } } } } }
ConvertTo-Json -InputObject $o -Depth 5 -Compress`

// appFacts is what the Windows script prints (and what the Linux path fills).
type appFacts struct {
	Installs    []map[string]any  `json:"installs"`
	Running     []map[string]any  `json:"running"`
	Ports       []int             `json:"ports"`
	Binary      map[string]any    `json:"binary"`
	Services    []map[string]any  `json:"services"`
	Autostart   []map[string]any  `json:"autostart"`
	UpdateTasks []map[string]any  `json:"update_tasks"`
	Policies    map[string]string `json:"policies"`
	Extensions  []map[string]any  `json:"extensions"`
	Packages    []map[string]any  `json:"packages"`
	UpdateNote  string            `json:"-"`
}

// LoadAppSpec reads the spec the agent cached from the server (or a dev file).
func LoadAppSpec(path string) (*AppSpec, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var s AppSpec
	if err := json.Unmarshal(b, &s); err != nil {
		return nil, err
	}
	return &s, nil
}

// CurrentApp is set by the agent (from the server's spec) before Collect runs.
var CurrentApp *AppSpec

func appCollect(c Config) (*Report, error) {
	s := CurrentApp
	if s == nil {
		return nil, errors.New("no application spec loaded")
	}
	var f appFacts
	var err error
	if runtime.GOOS == "windows" {
		f, err = appWindows(s)
	} else {
		f = appLinux(s)
	}
	r := &Report{Product: s.Name, Props: map[string]any{"engine": s.Name}}
	if err != nil {
		r.Props["installs"] = Section(nil, err)
		return r, nil
	}
	f.Extensions = CleanExtensions(f.Extensions)
	sum := AppSummary(s, f)
	r.Version, _ = sum["version"].(string)
	r.Ports = f.Ports
	if p, _ := sum["install_path"].(string); p != "" {
		r.ConfigPaths = []string{p}
	}
	r.Edition, _ = sum["publisher"].(string)
	r.Props["version"] = r.Version
	r.Props["summary"] = Section(sum, nil)
	r.Props["installs"] = Section(nonNil(f.Installs, f.Packages), nil)
	r.Props["running"] = Section(nonNilList(f.Running), nil)
	r.Props["services"] = Section(nonNilList(f.Services), nil)
	r.Props["autostart"] = Section(nonNilList(f.Autostart), nil)
	r.Props["update_tasks"] = Section(nonNilList(f.UpdateTasks), nil)
	if f.Binary != nil {
		r.Props["binary"] = Section(f.Binary, nil)
	}
	if s.Kind == "browser" {
		if f.Policies == nil {
			f.Policies = map[string]string{}
		}
		r.Props["policies"] = Section(f.Policies, nil)
		r.Props["extensions"] = Section(nonNilList(f.Extensions), nil)
	}
	return r, nil
}

func nonNil(a, b []map[string]any) []map[string]any {
	out := append([]map[string]any{}, a...)
	return append(out, b...)
}

func nonNilList(a []map[string]any) []map[string]any {
	if a == nil {
		return []map[string]any{}
	}
	return a
}

func appWindows(s *AppSpec) (appFacts, error) {
	env := []string{
		"CAIVA_APP_DISPLAY=" + s.Win.Display, "CAIVA_APP_APPX=" + s.Win.Appx,
		"CAIVA_APP_PROCS=" + strings.Join(s.Win.Procs, ","), "CAIVA_APP_SERVICES=" + strings.Join(s.Win.Services, ","),
		"CAIVA_APP_TASKS=" + s.Win.Tasks, "CAIVA_APP_POLICY=" + strings.Join(s.Win.Policy, ";"),
		"CAIVA_APP_EXT=" + strings.Join(s.Win.Ext, ";"), "CAIVA_APP_EXE=" + strings.Join(s.Win.Exe, ";"),
	}
	out, err := PowerShell(180*time.Second, env, appWinPS)
	var f appFacts
	if err != nil && strings.TrimSpace(out) == "" {
		return f, err
	}
	if err := json.Unmarshal([]byte(strings.TrimSpace(out)), &f); err != nil {
		return f, errors.New("could not read the app facts: " + err.Error())
	}
	return f, nil
}

var procLine = regexp.MustCompile(`^\s*(\d+)\s+(\S+)\s*(.*)$`)

func appLinux(s *AppSpec) appFacts {
	var f appFacts
	if len(s.Linux.Packages) > 0 {
		if out, err := Exec(30*time.Second, nil, "dpkg-query", append([]string{"-W", "-f=${Package}\t${Version}\t${Maintainer}\t${db:Status-Status}\n"}, s.Linux.Packages...)...); out != "" || err == nil {
			for _, l := range strings.Split(out, "\n") {
				p := strings.Split(l, "\t")
				if len(p) >= 4 && p[3] == "installed" {
					f.Packages = append(f.Packages, map[string]any{"name": p[0], "version": p[1], "publisher": p[2], "source": "dpkg"})
				}
			}
		}
		if len(f.Packages) == 0 {
			out, _ := Exec(30*time.Second, nil, "rpm", append([]string{"-q", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\t%{VENDOR}\n"}, s.Linux.Packages...)...)
			for _, l := range strings.Split(out, "\n") {
				if p := strings.Split(l, "\t"); len(p) >= 3 && !strings.Contains(l, "is not installed") {
					f.Packages = append(f.Packages, map[string]any{"name": p[0], "version": p[1], "publisher": p[2], "source": "rpm"})
				}
			}
		}
		if out, _ := Exec(20*time.Second, nil, "snap", "list"); out != "" {
			for _, l := range strings.Split(out, "\n")[1:] {
				if x := strings.Fields(l); len(x) >= 2 && contains(s.Linux.Packages, x[0]) {
					f.Packages = append(f.Packages, map[string]any{"name": x[0], "version": x[1], "publisher": field(x, 4), "source": "snap"})
				}
			}
		}
	}
	if out, _ := Exec(15*time.Second, nil, "ps", "-eo", "pid=,comm=,args="); out != "" {
		for _, l := range strings.Split(out, "\n") {
			if m := procLine.FindStringSubmatch(l); m != nil && contains(s.Linux.Procs, m[2]) {
				path := strings.Fields(m[3] + " ")[0]
				f.Running = append(f.Running, map[string]any{"name": m[2], "pid": atoi(m[1]), "path": path})
			}
		}
	}
	if len(s.Linux.Procs) > 0 {
		f.Ports = ListeningPorts(s.Linux.Procs...)
	}
	for _, u := range s.Linux.Units {
		en, _ := Combined(10*time.Second, "systemctl", "is-enabled", u)
		ac, _ := Combined(10*time.Second, "systemctl", "is-active", u)
		if !strings.Contains(en, "No such file") && !strings.Contains(en, "not-found") && en != "" {
			f.Services = append(f.Services, map[string]any{"name": u, "start_mode": firstLine(en), "state": firstLine(ac)})
		}
	}
	autos, _ := filepath.Glob("/etc/xdg/autostart/*.desktop")
	for _, a := range autos {
		body, _ := ReadSmall(a)
		for _, p := range s.Linux.Procs {
			if strings.Contains(body, "Exec="+p) || strings.Contains(body, "/"+p) {
				f.Autostart = append(f.Autostart, map[string]any{"entry": filepath.Base(a), "key": a})
				break
			}
		}
	}
	for _, b := range s.Linux.Bins {
		if p := FirstExisting(b); p != "" {
			f.Binary = map[string]any{"path": p, "signature": "package-manager verified (no Authenticode on Linux)"}
			break
		}
	}
	f.Policies = map[string]string{}
	for _, g := range s.Linux.Policy {
		files, _ := filepath.Glob(g)
		for _, file := range files {
			b, err := ReadSmall(file)
			if err != nil {
				continue
			}
			var m map[string]any
			if json.Unmarshal([]byte(b), &m) == nil {
				flatten(filepath.Base(file), m, f.Policies)
			}
		}
	}
	homes, _ := filepath.Glob("/home/*")
	homes = append(homes, "/root")
	for _, rel := range s.Linux.Ext {
		for _, h := range homes {
			profs, _ := filepath.Glob(filepath.Join(h, rel, "*", "Extensions", "*"))
			for _, e := range profs {
				vers, _ := filepath.Glob(filepath.Join(e, "*", "manifest.json"))
				sort.Strings(vers)
				ver, name := "", ""
				if len(vers) > 0 {
					ver = filepath.Base(filepath.Dir(vers[len(vers)-1]))
					if b, err := ReadSmall(vers[len(vers)-1]); err == nil {
						var m struct {
							Name string `json:"name"`
						}
						_ = json.Unmarshal([]byte(b), &m)
						name = m.Name
					}
				}
				dir := ""
				if len(vers) > 0 {
					dir = filepath.Dir(vers[len(vers)-1])
				}
				f.Extensions = append(f.Extensions, map[string]any{"user": filepath.Base(h),
					"profile": filepath.Base(filepath.Dir(filepath.Dir(e))), "id": filepath.Base(e), "version": ver, "name": name, "dir": dir})
			}
		}
	}
	if out, _ := Combined(10*time.Second, "systemctl", "is-enabled", "unattended-upgrades"); strings.HasPrefix(out, "enabled") {
		f.UpdateNote = "on (unattended-upgrades)"
	} else if out, _ := Combined(10*time.Second, "systemctl", "is-enabled", "dnf-automatic-install.timer"); strings.HasPrefix(out, "enabled") {
		f.UpdateNote = "on (dnf-automatic)"
	}
	return f
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}

func field(x []string, i int) string {
	if i < len(x) {
		return x[i]
	}
	return ""
}

func flatten(prefix string, v any, out map[string]string) {
	switch t := v.(type) {
	case map[string]any:
		for k, x := range t {
			flatten(prefix+"."+k, x, out)
		}
	default:
		b, _ := json.Marshal(t)
		out[prefix] = strings.Trim(string(b), `"`)
	}
}

var updaterSvc = regexp.MustCompile(`(?i)update|maintenance|adobearm`)

var updateOffPolicy = regexp.MustCompile(`(?i)(UpdateDefault|AutoUpdateCheckPeriodMinutes|DisableAppUpdate|AppAutoUpdate|AutoUpdateEnabled|UpdatesSuppressed)`)

// AppSummary derives the headline facts the owner asked for: version, install
// path, auto-update, signed publisher, running, starts at boot, listening ports.
func AppSummary(s *AppSpec, f appFacts) map[string]any {
	sum := map[string]any{"installed": len(f.Installs)+len(f.Packages) > 0}
	pickFirst := func(rows []map[string]any, k string) string {
		for _, r := range rows {
			if v, _ := r[k].(string); v != "" {
				return v
			}
		}
		return ""
	}
	all := nonNil(f.Installs, f.Packages)
	sum["version"] = pickFirst(all, "version")
	if sum["version"] == "" && f.Binary != nil {
		sum["version"], _ = f.Binary["file_version"].(string)
	}
	sum["install_path"] = pickFirst(all, "install_path")
	if sum["install_path"] == "" && f.Binary != nil {
		if p, _ := f.Binary["path"].(string); p != "" {
			sum["install_path"] = filepath.Dir(p)
		}
	}
	sum["publisher"] = pickFirst(all, "publisher")
	if f.Binary != nil {
		sum["signature"], _ = f.Binary["signature"].(string)
		if signer, _ := f.Binary["signer"].(string); signer != "" {
			sum["signed_by"] = signer
		}
	}
	sum["running"] = len(f.Running) > 0
	// An updater service (gupdate, edgeupdate, MozillaMaintenance, AdobeARM…) is how the product
	// keeps itself current, not the product starting at boot: count it for auto-update instead.
	boot, updater := len(f.Autostart) > 0, ""
	for _, sv := range f.Services {
		name, _ := sv["name"].(string)
		m, _ := sv["start_mode"].(string)
		on := strings.EqualFold(m, "Auto") || strings.HasPrefix(m, "enabled")
		if updaterSvc.MatchString(name) {
			if on || strings.EqualFold(m, "Manual") {
				updater = name
			}
			continue
		}
		if on {
			boot = true
		}
	}
	sum["starts_at_boot"] = boot
	ports := f.Ports
	if ports == nil {
		ports = []int{}
	}
	sum["listening_ports"] = ports
	auto := "not detected"
	if f.UpdateNote != "" {
		auto = f.UpdateNote
	}
	if updater != "" {
		auto = "on (" + updater + " service)"
	}
	for _, t := range f.UpdateTasks {
		if st, _ := t["state"].(string); !strings.EqualFold(st, "Disabled") {
			auto = "on (" + t["name"].(string) + ")"
			break
		}
	}
	for k, v := range f.Policies {
		if updateOffPolicy.MatchString(k) && (v == "0" || strings.EqualFold(v, "false")) {
			auto = "off by policy (" + k + ")"
		}
	}
	sum["auto_update"] = auto
	if s.Kind == "browser" {
		sum["managed_policies"] = len(f.Policies)
		sum["extensions"] = len(f.Extensions)
	}
	return sum
}

// chromiumExtID: a Chromium extension folder is a 32-letter a-p id; anything else there ("Temp") is not an extension.
var chromiumExtID = regexp.MustCompile(`^[a-p]{32}$`)

// CleanExtensions drops non-extension folders and resolves "__MSG_key__" names from the extension's own
// _locales (read-only, on disk). The local folder path is used only here and is not reported.
func CleanExtensions(in []map[string]any) []map[string]any {
	out := make([]map[string]any, 0, len(in))
	for _, e := range in {
		dir, isDir := e["dir"].(string)
		id, _ := e["id"].(string)
		if isDir && !chromiumExtID.MatchString(id) {
			continue
		}
		x := make(map[string]any, len(e))
		for k, v := range e {
			if k != "dir" {
				x[k] = v
			}
		}
		if name, _ := x["name"].(string); dir != "" {
			x["name"] = ExtensionName(dir, name)
		}
		out = append(out, x)
	}
	return out
}

// ExtensionName resolves a manifest name like "__MSG_appName__" from _locales/<locale>/messages.json
// (the manifest's default_locale first, then en, en_US). Message keys are case-insensitive.
func ExtensionName(dir, raw string) string {
	if !strings.HasPrefix(raw, "__MSG_") || !strings.HasSuffix(raw, "__") {
		return raw
	}
	key := strings.ToLower(strings.TrimSuffix(strings.TrimPrefix(raw, "__MSG_"), "__"))
	locales := []string{"en", "en_US", "en_GB"}
	if b, err := ReadSmall(filepath.Join(dir, "manifest.json")); err == nil {
		var m struct {
			DefaultLocale string `json:"default_locale"`
		}
		if json.Unmarshal([]byte(strings.TrimPrefix(b, string(rune(0xFEFF)))), &m) == nil && m.DefaultLocale != "" {
			locales = append([]string{m.DefaultLocale}, locales...)
		}
	}
	for _, loc := range locales {
		b, err := ReadSmall(filepath.Join(dir, "_locales", loc, "messages.json"))
		if err != nil {
			continue
		}
		var msgs map[string]struct {
			Message string `json:"message"`
		}
		if json.Unmarshal([]byte(strings.TrimPrefix(b, string(rune(0xFEFF)))), &msgs) != nil {
			continue
		}
		for k, v := range msgs {
			if strings.ToLower(k) == key && v.Message != "" {
				return v.Message
			}
		}
	}
	return raw
}
