package collectors

import (
	"encoding/json"
	"errors"
	"regexp"
	"sort"
	"strings"
	"time"
)

func init() {
	register(&Collector{Key: "iis", Name: "Microsoft IIS", Kind: "webserver",
		OS: []string{"windows"}, Collect: iisCollect})
}

// iisPS reads IIS facts read-only: InetStp registry, sites/bindings, app pools,
// the server-level (APPHOST) settings the CIS IIS benchmark checks, custom
// headers, and the SCHANNEL protocol switches. Prints one JSON object.
const iisPS = `$ErrorActionPreference='SilentlyContinue'
$o=[ordered]@{}
$s=Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\InetStp'
if(-not $s){ ConvertTo-Json -InputObject @{error='IIS is not installed (no InetStp registry key)'} -Compress; exit }
$o.version="$($s.MajorVersion).$($s.MinorVersion)"; $o.version_string=[string]$s.VersionString; $o.install_path=[string]$s.InstallPath
Import-Module WebAdministration
$o.sites=@(Get-Website | ForEach-Object { [pscustomobject]@{name=$_.Name; state=[string]$_.State; physical_path=[string]$_.PhysicalPath; app_pool=[string]$_.applicationPool; bindings=(($_.bindings.Collection | ForEach-Object { "$($_.protocol) $($_.bindingInformation)" }) -join ', ')} })
$o.app_pools=@(Get-ChildItem IIS:\AppPools | ForEach-Object { [pscustomobject]@{name=$_.Name; identity=[string]$_.processModel.identityType; runtime=[string]$_.managedRuntimeVersion; pipeline=[string]$_.managedPipelineMode; state=[string]$_.State} })
function P($f,$n){ $v=Get-WebConfigurationProperty -PSPath 'MACHINE/WEBROOT/APPHOST' -Filter $f -Name $n; if($v -eq $null){return $null}; if($v.PSObject.Properties['Value']){return [string]$v.Value}; return [string]$v }
$rf='system.webServer/security/requestFiltering'; $au='system.webServer/security/authentication'; $lf='system.applicationHost/sites/siteDefaults/logFile'
$o.settings=[ordered]@{
 'directoryBrowse.enabled'=(P 'system.webServer/directoryBrowse' 'enabled')
 'httpErrors.errorMode'=(P 'system.webServer/httpErrors' 'errorMode')
 'requestFiltering.allowDoubleEscaping'=(P $rf 'allowDoubleEscaping')
 'requestFiltering.allowHighBitCharacters'=(P $rf 'allowHighBitCharacters')
 'requestLimits.maxAllowedContentLength'=(P "$rf/requestLimits" 'maxAllowedContentLength')
 'requestLimits.maxUrl'=(P "$rf/requestLimits" 'maxUrl')
 'requestLimits.maxQueryString'=(P "$rf/requestLimits" 'maxQueryString')
 'verbs.allowUnlisted'=(P "$rf/verbs" 'allowUnlisted')
 'fileExtensions.allowUnlisted'=(P "$rf/fileExtensions" 'allowUnlisted')
 'anonymousAuthentication.enabled'=(P "$au/anonymousAuthentication" 'enabled')
 'anonymousAuthentication.userName'=(P "$au/anonymousAuthentication" 'userName')
 'basicAuthentication.enabled'=(P "$au/basicAuthentication" 'enabled')
 'windowsAuthentication.enabled'=(P "$au/windowsAuthentication" 'enabled')
 'handlers.accessPolicy'=(P 'system.webServer/handlers' 'accessPolicy')
 'isapiCgiRestriction.notListedIsapisAllowed'=(P 'system.webServer/security/isapiCgiRestriction' 'notListedIsapisAllowed')
 'isapiCgiRestriction.notListedCgisAllowed'=(P 'system.webServer/security/isapiCgiRestriction' 'notListedCgisAllowed')
 'dynamicIpSecurity.denyByConcurrentRequests'=(P 'system.webServer/security/dynamicIpSecurity/denyByConcurrentRequests' 'enabled')
 'httpLogging.dontLog'=(P 'system.webServer/httpLogging' 'dontLog')
 'log.logFormat'=(P $lf 'logFormat')
 'log.directory'=(P $lf 'directory')
 'log.logExtFileFlags'=(P $lf 'logExtFileFlags')
}
$h=(Get-WebConfigurationProperty -PSPath 'MACHINE/WEBROOT/APPHOST' -Filter 'system.webServer/httpProtocol/customHeaders' -Name '.').Collection
$o.custom_headers=@($h | ForEach-Object { "$($_.name): $($_.value)" })
$o.schannel=[ordered]@{}
foreach($p in 'SSL 2.0','SSL 3.0','TLS 1.0','TLS 1.1','TLS 1.2','TLS 1.3'){ $k=Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\SecurityProviders\SCHANNEL\Protocols\$p\Server"
 $o.schannel[$p]= if($k){ "Enabled=$($k.Enabled); DisabledByDefault=$($k.DisabledByDefault)" } else { 'not set (Windows default)' } }
ConvertTo-Json -InputObject $o -Depth 5 -Compress`

type iisFacts struct {
	Error         string            `json:"error"`
	Version       string            `json:"version"`
	VersionString string            `json:"version_string"`
	InstallPath   string            `json:"install_path"`
	Sites         []map[string]any  `json:"sites"`
	AppPools      []map[string]any  `json:"app_pools"`
	Settings      map[string]any    `json:"settings"`
	CustomHeaders []string          `json:"custom_headers"`
	Schannel      map[string]string `json:"schannel"`
}

var bindingPort = regexp.MustCompile(`^(?:https?|net\.\w+)\s+[^:]*:(\d+):`)

// IISBindingPorts pulls ports out of "http *:80:, https *:443:host" binding strings.
func IISBindingPorts(sites []map[string]any) []int {
	seen := map[int]bool{}
	var ports []int
	for _, s := range sites {
		b, _ := s["bindings"].(string)
		for _, one := range strings.Split(b, ",") {
			if m := bindingPort.FindStringSubmatch(strings.TrimSpace(one)); m != nil {
				if p := atoi(m[1]); p > 0 && !seen[p] {
					seen[p] = true
					ports = append(ports, p)
				}
			}
		}
	}
	sort.Ints(ports)
	return ports
}

func iisCollect(c Config) (*Report, error) {
	r := &Report{Product: "Internet Information Services", Props: map[string]any{"engine": "IIS", "host": "localhost"}}
	out, err := PowerShell(120*time.Second, nil, iisPS)
	var f iisFacts
	if err == nil {
		err = json.Unmarshal([]byte(strings.TrimSpace(out)), &f)
	}
	if err == nil && f.Error != "" {
		err = errors.New(f.Error)
	}
	if err != nil {
		r.Props["instance"] = Section(nil, err)
		return r, nil
	}
	r.Version = FirstVersion(f.Version)
	r.Ports = IISBindingPorts(f.Sites)
	r.ConfigPaths = []string{`C:\Windows\System32\inetsrv\config\applicationHost.config`}
	r.Props["version"] = r.Version
	if len(r.Ports) > 0 {
		r.Props["port"] = r.Ports[0]
	}
	r.Props["instance"] = Section(map[string]any{"version": r.Version, "version_string": f.VersionString, "install_path": f.InstallPath,
		"sites": len(f.Sites), "app_pools": len(f.AppPools)}, nil)
	r.Props["sites"] = Section(f.Sites, nil)
	r.Props["app_pools"] = Section(f.AppPools, nil)
	r.Props["settings"] = Section(f.Settings, nil)
	r.Props["headers"] = Section(f.CustomHeaders, nil)
	r.Props["tls"] = Section(f.Schannel, nil)
	return r, nil
}
