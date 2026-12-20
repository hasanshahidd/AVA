package main

// Installed-program inventory (agent >= 1.3.5): every program on the host with its publisher, install
// folder, install date and scope (machine / per-user / store / package), not just name + version.
// Windows: all uninstall keys (64-bit, 32-bit, every user's hive). Linux: dpkg (installed only) or rpm.
// macOS: every application bundle (system_profiler) plus Homebrew.

import (
	"context"
	"encoding/json"
	"os/exec"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"time"

	"avaagent/collectors"
)

type sw struct {
	Name            string `json:"name"`
	Version         string `json:"version"`
	Publisher       string `json:"publisher,omitempty"`
	InstallLocation string `json:"install_location,omitempty"`
	InstallDate     string `json:"install_date,omitempty"`
	Scope           string `json:"scope,omitempty"`
	Source          string `json:"source,omitempty"`
	// Linux packages (agent >= 1.5.3): the CVE feeds are keyed by source package and need rpm's full version.
	Release       string `json:"release,omitempty"`
	Epoch         string `json:"epoch,omitempty"`
	SourcePackage string `json:"source_package,omitempty"`
	SourceVersion string `json:"source_version,omitempty"`
	Module        string `json:"module,omitempty"`
}

const winSoftwarePS = `$ErrorActionPreference='SilentlyContinue'
$k=@('HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*','HKLM:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*')
foreach($u in @(Get-ChildItem Registry::HKEY_USERS | Where-Object { $_.PSChildName -match '^S-1-5-21-[\d-]+$' })){ $k+="Registry::HKEY_USERS\$($u.PSChildName)\Software\Microsoft\Windows\CurrentVersion\Uninstall\*" }
$r=@(Get-ItemProperty $k | Where-Object { $_.DisplayName } | ForEach-Object { [pscustomobject]@{n=[string]$_.DisplayName; v=[string]$_.DisplayVersion; p=[string]$_.Publisher; l=[string]$_.InstallLocation; d=[string]$_.InstallDate; s=$(if($_.PSPath -match 'HKEY_USERS'){'per-user'}else{'machine'})} })
ConvertTo-Json -InputObject $r -Compress`

// The older name|version query: used only if the JSON one fails, so the host never reports an empty list.
const winSoftwareLegacyPS = `Get-ItemProperty HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*,` +
	`HKLM:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\* ` +
	`| Where-Object {$_.DisplayName} | ForEach-Object {"$($_.DisplayName)|$($_.DisplayVersion)"}`

func software() []sw {
	switch runtime.GOOS {
	case "windows":
		out, _ := collectors.PowerShell(90*time.Second, nil, winSoftwarePS) // a script file: UTF-8 names survive
		if list, ok := parseWinSoftware(out); ok {
			return list
		}
		return parseLines(run("powershell", "-NoProfile", "-Command", winSoftwareLegacyPS), "|", "")
	case "darwin":
		list := parseMacApps(runFor(120*time.Second, "system_profiler", "SPApplicationsDataType", "-json", "-detailLevel", "mini"))
		return append(list, parseLines(run("brew", "list", "--versions"), " ", "homebrew")...)
	}
	if out := run("dpkg-query", "-W", "-f=${Package}\t${Version}\t${Maintainer}\t${db:Status-Status}\t${source:Package}\t${source:Version}\n"); out != "" {
		return parseDpkg(out)
	}
	const q = "%{NAME}\t%{VERSION}\t%{VENDOR}\t%{INSTALLTIME}\t%{RELEASE}\t%{EPOCH}\t%{SOURCERPM}"
	if out := run("rpm", "-qa", "--qf", q+"\t%{MODULARITYLABEL}\n"); out != "" {
		return parseRpm(out)
	}
	return parseRpm(run("rpm", "-qa", "--qf", q+"\n")) // an old rpm rejects a query that names MODULARITYLABEL
}

// runFor is run() with a time limit (a hung inventory query must not stall the hourly report).
func runFor(timeout time.Duration, name string, args ...string) string {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	out, err := exec.CommandContext(ctx, name, args...).Output()
	if err != nil && len(out) == 0 {
		return ""
	}
	return strings.TrimSpace(string(out))
}

func parseWinSoftware(out string) ([]sw, bool) {
	if i := strings.Index(out, "["); i >= 0 {
		out = out[i:]
	}
	var rows []struct{ N, V, P, L, D, S string }
	if out == "" || json.Unmarshal([]byte(out), &rows) != nil || len(rows) == 0 {
		return nil, false
	}
	list := make([]sw, 0, len(rows))
	for _, r := range rows {
		if strings.TrimSpace(r.N) == "" {
			continue
		}
		list = append(list, sw{Name: strings.TrimSpace(r.N), Version: strings.TrimSpace(r.V), Publisher: strings.TrimSpace(r.P),
			InstallLocation: strings.TrimRight(strings.TrimSpace(r.L), `\`), InstallDate: normDate(r.D), Scope: r.S})
	}
	return list, len(list) > 0
}

// parseLines reads "name<sep>version" lines (legacy Windows query, Homebrew).
func parseLines(out, sep, source string) []sw {
	var list []sw
	for _, line := range strings.Split(out, "\n") {
		p := strings.SplitN(strings.TrimSpace(line), sep, 2)
		if p[0] == "" {
			continue
		}
		s := sw{Name: p[0], Source: source}
		if len(p) == 2 {
			s.Version = strings.TrimSpace(p[1])
		}
		list = append(list, s)
	}
	return list
}

func parseDpkg(out string) []sw {
	var list []sw
	for _, line := range strings.Split(out, "\n") {
		p := strings.Split(line, "\t")
		if p[0] == "" || (len(p) >= 4 && p[3] != "installed") { // removed packages leave config-only rows
			continue
		}
		s := sw{Name: p[0], Scope: "package", Source: "dpkg"}
		if len(p) >= 2 {
			s.Version = p[1]
		}
		if len(p) >= 3 {
			s.Publisher = p[2]
		}
		if len(p) >= 6 {
			s.SourcePackage, s.SourceVersion = p[4], p[5]
		}
		list = append(list, s)
	}
	return list
}

func parseRpm(out string) []sw {
	var list []sw
	for _, line := range strings.Split(out, "\n") {
		p := strings.Split(line, "\t")
		if p[0] == "" {
			continue
		}
		s := sw{Name: p[0], Scope: "package", Source: "rpm"}
		if len(p) >= 2 {
			s.Version = p[1]
		}
		if len(p) >= 3 && p[2] != "(none)" {
			s.Publisher = p[2]
		}
		if len(p) >= 4 {
			s.InstallDate = normDate(p[3])
		}
		if len(p) >= 7 {
			s.Release, s.Epoch = notNone(p[4]), notNone(p[5])
			if src := strings.Split(strings.TrimSuffix(p[6], ".src.rpm"), "-"); len(src) >= 3 { // openssl-1.1.1k-5.el8
				n := len(src)
				s.SourcePackage, s.SourceVersion = strings.Join(src[:n-2], "-"), src[n-2]+"-"+src[n-1]
			}
		}
		if len(p) >= 8 {
			s.Module = notNone(p[7])
		}
		list = append(list, s)
	}
	return list
}

// notNone: rpm prints "(none)" for a tag the package does not have.
func notNone(v string) string {
	if v == "(none)" {
		return ""
	}
	return v
}

var signerName = regexp.MustCompile(`^(?:Developer ID Application|Apple Mac OS Application Signing|Apple Development):\s*(.*?)\s*(?:\([A-Z0-9]+\))?$`)

func parseMacApps(out string) []sw {
	var doc struct {
		Apps []struct {
			Name     string   `json:"_name"`
			Version  string   `json:"version"`
			Path     string   `json:"path"`
			From     string   `json:"obtained_from"`
			SignedBy []string `json:"signed_by"`
			Modified string   `json:"lastModified"`
		} `json:"SPApplicationsDataType"`
	}
	if json.Unmarshal([]byte(out), &doc) != nil {
		return nil
	}
	var list []sw
	for _, a := range doc.Apps {
		if a.Name == "" || strings.HasPrefix(a.Path, "/System/") { // the OS's own bundles are the OS, not installed software
			continue
		}
		s := sw{Name: a.Name, Version: a.Version, InstallLocation: a.Path, InstallDate: normDate(a.Modified), Scope: "machine", Source: "application"}
		if strings.HasPrefix(a.Path, "/Users/") {
			s.Scope = "per-user"
		}
		if a.From == "mac_app_store" {
			s.Scope = "store app"
		}
		if len(a.SignedBy) > 0 {
			if m := signerName.FindStringSubmatch(a.SignedBy[0]); m != nil {
				s.Publisher = m[1]
			} else if a.From == "apple" {
				s.Publisher = "Apple"
			}
		}
		list = append(list, s)
	}
	return list
}

// normDate makes the install dates the OSes give one form (YYYY-MM-DD): Windows "20241105", rpm epoch seconds,
// macOS RFC 3339. Anything else is dropped.
func normDate(v string) string {
	v = strings.TrimSpace(v)
	switch {
	case len(v) == 8 && isDigits(v):
		return v[:4] + "-" + v[4:6] + "-" + v[6:]
	case len(v) >= 9 && len(v) <= 10 && isDigits(v):
		n, _ := strconv.ParseInt(v, 10, 64)
		return time.Unix(n, 0).UTC().Format("2006-01-02")
	case len(v) >= 10 && v[4] == '-' && v[7] == '-':
		return v[:10]
	}
	return ""
}

func isDigits(v string) bool {
	for _, c := range v {
		if c < '0' || c > '9' {
			return false
		}
	}
	return v != ""
}
