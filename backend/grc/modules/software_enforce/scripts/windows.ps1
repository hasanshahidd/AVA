# CAIVA software enforcement on an agentless Windows PC (run by the server over WinRM; software_enforce/agentless.py).
# Same rules and result as the agent (agent/sw_enforce.go, ai_actions.go): acts only inside the exact install folders
# this PC's software list recorded, every one of which must still be listed; never a system or shared folder, a link,
# or a security tool. Input: $CaivaIn (base64 JSON: kind, name, publisher, locations, rule, applied, notice), set by
# the server on the line before this script. Output: one line "CAIVA_RESULT:<json>".
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$out = [ordered]@{ state = 'failed'; detail = ''; programs = @(); stopped = 0; still_running = 0; privileged = $false
    notice = $false; files = @(); processes = @(); applied = @(); values = @(); uninstall = ''; uninstall_why = ''
    exit_code = $null }
$Protected = @('msmpeng', 'mssense', 'sensecnc', 'nissrv', 'csfalconservice', 'csfalconcontainer', 'falcond',
    'sentinelagent', 'sentinelone', 'cylancesvc', 'cb', 'repmgr', 'xagt', 'taniumclient', 'elastic-agent',
    'elastic-endpoint', 'wdavdaemon', 'ava-agent', 'avaagent', 'ava-swagent')
$UserDirs = @('appdata', 'local', 'roaming', 'locallow', 'programs', 'documents', 'desktop', 'downloads', 'temp', 'onedrive')
$MaxFiles = 200; $MaxVisited = 4000; $MaxDepth = 4

function Norm($s) { ("$s" -replace '\s+', ' ').Trim().ToLowerInvariant() }
function Clean($p) { "$p".Trim().TrimEnd('\', '/') }
function Base($p) { [IO.Path]::GetFileName($p) }
function IsProtected($p) { $Protected -contains ([IO.Path]::GetFileNameWithoutExtension($p)).ToLowerInvariant() }
function InLoc($path, $loc) { "$path".ToLowerInvariant().StartsWith((Clean $loc).ToLowerInvariant() + '\') }

# a full local path with nothing to resolve (no ".." or "."), as given
function Plain($p) { "$p" -match '^[A-Za-z]:\\' -and [IO.Path]::GetFullPath("$p").TrimEnd('\') -eq (Clean $p) }

function LocWhy($loc) {
    if ($loc -match '^[\\/]{2}') { return 'its recorded install folder is a network or device path' }
    if ($loc -notmatch '^[A-Za-z]:\\') { return 'its recorded install folder is not a full path' }
    $c = (Clean $loc).ToLowerInvariant()
    $parts = $c.Split('\')
    $sys = (Clean $env:SystemRoot).ToLowerInvariant()
    if ($parts.Count -lt 3 -or $c -eq $sys -or $c.StartsWith($sys + '\')) {
        return 'its recorded install folder is a system or shared folder'
    }
    $last = $parts[-1]
    if (@('program files', 'program files (x86)', 'common files', 'programdata') -contains $last -or
        ($parts[1] -eq 'users' -and ($parts.Count -eq 3 -or $UserDirs -contains $last))) {
        return 'its recorded install folder is a shared folder'
    }
    if (-not (Plain $loc)) { return 'its recorded install folder is not a plain full path' }
    $p = Clean $loc   # the folder and every folder above it: a link (junction) anywhere could lead elsewhere
    while ($p.Length -gt 3) {
        $item = Get-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return 'its recorded install folder is a link' }
        $p = [IO.Path]::GetDirectoryName($p)   # Split-Path -LiteralPath -Parent fails on Windows PowerShell 5.1
    }
    return ''
}

# the program files inside a folder, at most $MaxDepth deep, links never followed, uninstallers left alone
function DirFiles($dir) {
    $files = New-Object System.Collections.Generic.List[string]
    $queue = New-Object System.Collections.Generic.Queue[object]
    $queue.Enqueue(@($dir, 1))
    $visited = 0
    while ($queue.Count -gt 0 -and $files.Count -lt $MaxFiles -and $visited -le $MaxVisited) {
        $d, $depth = $queue.Dequeue()
        foreach ($e in @(Get-ChildItem -LiteralPath $d -Force -ErrorAction SilentlyContinue)) {
            $visited++
            if ($visited -gt $MaxVisited -or $files.Count -ge $MaxFiles) { break }
            if ($e.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
            if ($e.PSIsContainer) { if ($depth -lt $MaxDepth) { $queue.Enqueue(@($e.FullName, ($depth + 1))) }; continue }
            if ($e.Extension -ieq '.exe' -and $e.Name -notmatch '^(unins|uninstall)\w*\.exe$' -and -not (IsProtected $e.FullName)) {
                $files.Add($e.FullName)
            }
        }
    }
    return ,$files.ToArray()
}

function Running($locs) {
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $p = $_.ExecutablePath
            $_.ProcessId -gt 4 -and $_.ProcessId -ne $PID -and $p -and -not (IsProtected $p) -and
            @($locs | Where-Object { InLoc $p $_ }).Count -gt 0 })
}

# ─── browser policy (= agent sw_browser*.go): our values in the browsers' numbered list policies ───
$ChromiumId = '^[a-p]{32}\z'   # \z: .NET $ also matches before a final newline
$FirefoxId = '^(\{[0-9a-f-]{36}\}|[a-z0-9._+-]{1,80}@[a-z0-9.-]{1,80})\z'
$HostRe = '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+\z'

# one numbered list: delete ours no longer wanted (only if it still holds our data), add the wanted values that are
# not there under any name at free names from 9001 up (a name freed here is reused); returns the record of ours after
# the change (what really happened, also on a failure) and the first error
function BrList($path, $ours, $wanted) {
    $r = @{ next = $ours; err = $null }
    try {
        if (-not (Test-Path -LiteralPath $path)) { New-Item -Path $path -Force | Out-Null }
        $key = Get-Item -LiteralPath $path
        $existing = @{}
        foreach ($n in $key.GetValueNames()) { if ($n) { $existing[$n] = [string]$key.GetValue($n) } }
        $next = @{}; $del = @()
        foreach ($n in @($ours.Keys)) {
            if ($existing[$n] -cne $ours[$n]) { continue }
            if ($wanted -ccontains $ours[$n]) { $next[$n] = $ours[$n] } else { $del += $n }
        }
        $r.next = $next
        foreach ($n in @($del)) {
            try { Remove-ItemProperty -LiteralPath $path -Name $n -ErrorAction Stop }
            catch { $next[$n] = $ours[$n]; $del = @($del | Where-Object { $_ -ne $n }); if (-not $r.err) { $r.err = "$($_.Exception.Message)" } }
        }
        $have = @{}
        foreach ($n in $existing.Keys) { if ($del -notcontains $n) { $have[$existing[$n]] = $true } }
        $i = 9001
        foreach ($w in $wanted) {
            if ($have[$w]) { continue }
            while ($existing.ContainsKey("$i") -and $del -notcontains "$i") { $i++ }
            try {
                New-ItemProperty -LiteralPath $path -Name "$i" -Value $w -PropertyType String -Force -ErrorAction Stop | Out-Null
                $next["$i"] = $w
            } catch { if (-not $r.err) { $r.err = "$($_.Exception.Message)" } }
            $have[$w] = $true; $i++
        }
    } catch { if (-not $r.err) { $r.err = "$($_.Exception.Message)" } }
    return $r
}

function Browser($in) {
    $vals = @($in.values | Where-Object { ($_.kind -eq 'extension' -and ($_.value -cmatch $ChromiumId -or $_.value -cmatch $FirefoxId)) -or
            ($_.kind -eq 'domain' -and $_.value.Length -le 253 -and $_.value -cmatch $HostRe) })
    if ($vals.Count -ne @($in.values).Count) { throw 'a value is not a valid site or extension id' }
    $ext = [string[]]@($vals | Where-Object { $_.kind -eq 'extension' -and $_.value -cmatch $ChromiumId } | ForEach-Object { $_.value } | Sort-Object)
    $dom = [string[]]@($vals | Where-Object { $_.kind -eq 'domain' } | ForEach-Object { $_.value } | Sort-Object)
    $ff = [string[]]@($dom | ForEach-Object { "*://$_/*"; "*://*.$_/*" })
    $base = 'HKLM:\SOFTWARE'
    $rec = "$base\$($in.prefix)browser"
    $ours = @{}
    foreach ($line in @((Get-ItemProperty -LiteralPath $rec -Name ours -ErrorAction SilentlyContinue).ours)) {
        $p = "$line".Split('|', 3); if ($p.Count -ne 3) { continue }
        if (-not $ours[$p[0]]) { $ours[$p[0]] = @{} }; $ours[$p[0]][$p[1]] = $p[2]
    }
    $lists = @(@('Chrome', "$base\Policies\Google\Chrome\ExtensionInstallBlocklist", $ext),
        @('Chrome', "$base\Policies\Google\Chrome\URLBlocklist", $dom),
        @('Edge', "$base\Policies\Microsoft\Edge\ExtensionInstallBlocklist", $ext),
        @('Edge', "$base\Policies\Microsoft\Edge\URLBlocklist", $dom),
        @('Firefox', "$base\Policies\Mozilla\Firefox\WebsiteFilter\Block", $ff))
    $done = @{}; $lines = @(); $firefox = $false
    foreach ($l in $lists) {
        $b, $path, $wanted = $l
        $mine = if ($ours[$path]) { $ours[$path] } else { @{} }
        if (-not @($wanted).Count -and -not $mine.Count) { continue }
        $got = BrList $path $mine @($wanted)
        $next, $err = $got.next, $got.err
        foreach ($n in $next.Keys) { $lines += "$path|$n|$($next[$n])" }
        if ($vals.Count) {
            if ($b -eq 'Firefox') { $firefox = $true }
            if (-not $done[$b]) { $done[$b] = $err }   # the first error of a browser stays
        }
    }
    $lines = [string[]]@($lines | Sort-Object)
    if ($lines.Count) {
        if (-not (Test-Path -LiteralPath $rec)) { New-Item -Path $rec -Force | Out-Null }
        New-ItemProperty -LiteralPath $rec -Name ours -Value $lines -PropertyType MultiString -Force | Out-Null
    } elseif (Test-Path -LiteralPath $rec) { Remove-Item -LiteralPath $rec -Recurse -Force }
    $res = @()
    foreach ($v in $vals) {
        $ok = @(); $bad = @()
        foreach ($b in @($done.Keys | Sort-Object)) {
            if ($b -eq 'Firefox' -and $v.kind -eq 'extension') { continue }
            if ($done[$b]) { $bad += "$b ($($done[$b]))" } else { $ok += $b }
        }
        $r = [ordered]@{ kind = $v.kind; value = $v.value; state = ''; detail = '' }
        if ($v.kind -eq 'extension' -and $v.value -cnotmatch $ChromiumId) { $r.state = 'not_supported'; $r.detail = 'Firefox extensions are not blocked in this version.' }
        elseif (-not $ok.Count -and -not $bad.Count) { $r.state = 'not_found'; $r.detail = 'No Chrome, Edge or Firefox on this PC.' }
        elseif ($bad.Count -and -not $ok.Count) { $r.state = 'failed'; $r.detail = 'Not blocked: ' + ($bad -join '; ') + '.' }
        else {
            $r.state = 'blocked'; $r.detail = 'Blocked in ' + ($ok -join ', ') + '.'
            if ($bad.Count) { $r.detail += ' Not in ' + ($bad -join '; ') + '.' }
            if ($v.kind -eq 'extension' -and $firefox) { $r.detail += ' Firefox: not for this extension.' }
        }
        $res += $r
    }
    return ,$res
}

# ─── uninstall (= agent sw_uninstall*.go): the one machine-wide uninstall entry of the item, run silently ───
$UninstBase = 'HKLM:\SOFTWARE'   # the lab test copy points this at HKCU
$UninstUsers = $true
$Unlocked = 'Its uninstaller, or a folder above it, can be changed by people who are not administrators, so CAIVA ' +
    'does not run it with system rights. Uninstall it by hand.'
$Trusted = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')

# no allow entry for anyone but SYSTEM / Administrators / TrustedInstaller grants a risky right (= agent swAdminOnly)
function AdminOnly($p, $risky, $ownerToo) {
    try { $acl = Get-Acl -LiteralPath $p } catch { return $false }
    if ($ownerToo) {
        $o = $acl.GetOwner([Security.Principal.SecurityIdentifier])
        if (-not $o -or $Trusted -notcontains $o.Value) { return $false }
    }
    foreach ($a in @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))) {
        if ("$($a.AccessControlType)" -ne 'Allow') { continue }
        if ($a.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) { continue }
        $m = [long][int]$a.FileSystemRights; if ($m -lt 0) { $m += 4294967296 }
        if (($m -band $risky) -eq 0) { continue }
        if ($Trusted -notcontains $a.IdentityReference.Value) { return $false }
    }
    return $true
}

# only admins can change the uninstaller, add a file beside it, or delete / rename / re-permission a folder above it
function Locked($exe) {
    $risky = [long](0x2 -bor 0x4 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x40000000 -bor 0x10000000)
    $dir = [IO.Path]::GetDirectoryName($exe)
    if (-not (AdminOnly $exe $risky $true) -or -not (AdminOnly $dir ($risky -bor 0x40) $true)) { return $false }
    $above = [long](0x10000 -bor 0x40 -bor 0x40000 -bor 0x80000 -bor 0x10000000)
    $p = [IO.Path]::GetDirectoryName($dir)
    while ($p) { if (-not (AdminOnly $p $above $false)) { return $false }; $p = [IO.Path]::GetDirectoryName($p) }
    return $true
}

$NoKnownSilent = 'Its uninstaller has no silent switch CAIVA knows (Windows Installer, a quiet uninstall entry, ' +
    'Inno Setup or NSIS), and a hidden window would wait forever. Uninstall it by hand, or keep it stopped.'

function ParseCmd($s) {
    $s = "$s".Trim()
    if ($s.StartsWith('"')) {
        $i = $s.IndexOf('"', 1)
        if ($i -lt 0) { return @('', '') }
        return @($s.Substring(1, $i - 1), $s.Substring($i + 1).Trim())
    }
    $i = $s.ToLowerInvariant().IndexOf('.exe')
    if ($i -ge 0) { return @($s.Substring(0, $i + 4), $s.Substring($i + 4).Trim()) }
    return @('', '')
}

# the uninstaller is a plain program file inside one of the item's own (allowed) folders
function UninstOwn($exe, $locs) {
    if (-not $exe -or $exe -notmatch '^[A-Za-z]:\\' -or -not (Plain $exe) -or $exe -notmatch '\.exe$' -or (IsProtected $exe)) { return $false }
    $sys = (Clean $env:SystemRoot).ToLowerInvariant()
    if ($exe.ToLowerInvariant().StartsWith($sys + '\')) { return $false }
    $item = Get-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue
    if (-not $item -or $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
    $d = [IO.Path]::GetDirectoryName($exe)   # no junction anywhere above it
    while ($d -and $d.Length -gt 3) {
        $i = Get-Item -LiteralPath $d -Force -ErrorAction SilentlyContinue
        if (-not $i -or ($i.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
        $d = [IO.Path]::GetDirectoryName($d)
    }
    return [bool]@($locs | Where-Object { -not (LocWhy $_) -and (InLoc $exe $_) }).Count
}

function UninstHits($root, $in, $locs) {
    $hits = @()
    foreach ($k in @(Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue)) {
        $p = Get-ItemProperty -LiteralPath $k.PSPath -ErrorAction SilentlyContinue
        if (-not $p -or (Norm $p.DisplayName) -ne (Norm $in.name) -or (Norm $p.Publisher) -ne (Norm $in.publisher)) { continue }
        $loc = "$($p.InstallLocation)".Trim().Trim('"')
        if (-not $loc -or -not @($locs | Where-Object { (Clean $_) -ieq (Clean $loc) }).Count) { continue }
        $hits += [pscustomobject]@{ name = [string]$k.PSChildName; path = [string]$k.PSPath; p = $p; loc = $loc }
    }
    return ,$hits
}

function UninstallFind($in, $locs) {
    $r = @{ state = ''; why = ''; cmd = ''; exe = ''; args = ''; path = '' }
    if (-not $locs.Count) { $r.state = 'not_supported'; $r.why = 'No install folder is recorded for it on this PC, so CAIVA cannot tell its uninstall entry exactly.'; return $r }
    foreach ($l in $locs) { $w = LocWhy $l; if ($w) { $r.state = 'refused'; $r.why = "Not done: $w."; return $r } }
    $hits = @(); $seen = @{}
    foreach ($root in @("$UninstBase\Microsoft\Windows\CurrentVersion\Uninstall", "$UninstBase\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")) {
        foreach ($h in (UninstHits $root $in $locs)) {
            $id = ("$($h.name)|$($h.loc)|$($h.p.UninstallString)").ToLowerInvariant()
            if (-not $seen[$id]) { $seen[$id] = $true; $hits += $h }
        }
    }
    if (-not $hits.Count) {
        $user = $false
        if ($UninstUsers) {
            foreach ($u in @(Get-ChildItem Registry::HKEY_USERS -ErrorAction SilentlyContinue)) {
                if ((UninstHits "Registry::$($u.Name)\Software\Microsoft\Windows\CurrentVersion\Uninstall" $in $locs).Count) { $user = $true }
            }
        }
        if ($user) { $r.state = 'not_supported'; $r.why = 'It is installed for one user only (in their profile). Uninstalling it as that user is not in this version: uninstall it in their session, or keep it stopped.' }
        else { $r.state = 'changed'; $r.why = 'Its uninstall entry is not on this PC as recorded (name, publisher and install folder), so nothing was run.' }
        return $r
    }
    if ($hits.Count -gt 1) { $r.state = 'refused'; $r.why = 'More than one uninstall entry matches it, so CAIVA does not choose. Uninstall it by hand.'; return $r }
    $e = $hits[0]; $r.path = $e.path
    foreach ($l in $locs) {   # a security tool or the CAIVA agent among its files: never uninstalled
        $g = @(Get-ChildItem -LiteralPath $l -Recurse -Depth 3 -File -Force -ErrorAction SilentlyContinue |
                Where-Object { IsProtected $_.FullName } | Select-Object -First 1)
        if ($g.Count) { $r.state = 'refused'; $r.why = "Not done: its files include `"$($g[0].Name)`", a security tool or the CAIVA agent, which CAIVA never removes."; return $r }
    }
    if ("$($e.p.WindowsInstaller)" -eq '1' -and $e.name -match '^\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}\z') {
        $r.exe = Join-Path (Join-Path $env:SystemRoot 'System32') 'msiexec.exe'
        $r.args = "/x $($e.name.ToUpperInvariant()) /qn /norestart"
    }
    elseif ("$($e.p.QuietUninstallString)".Trim()) {
        $exe, $a = ParseCmd $e.p.QuietUninstallString
        if (-not (UninstOwn $exe $locs)) { $r.state = 'not_supported'; $r.why = 'Its quiet uninstall command does not run a program inside its own install folder.'; return $r }
        if (-not (Locked $exe)) { $r.state = 'not_supported'; $r.why = $Unlocked; return $r }
        $r.exe = $exe; $r.args = $a
    }
    else {
        $exe, $a = ParseCmd $e.p.UninstallString
        if (-not (UninstOwn $exe $locs)) {
            $r.state = 'not_supported'
            $r.why = if ("$($e.p.UninstallString)".Trim()) { 'Its uninstall command does not run a program inside its own install folder.' } else { 'Its uninstall entry has no uninstall command.' }
            return $r
        }
        if (-not (Locked $exe)) { $r.state = 'not_supported'; $r.why = $Unlocked; return $r }
        $dat = [IO.Path]::ChangeExtension($exe, '.dat')
        if ((Base $exe) -match '^unins\d{3}\.exe\z' -and (Test-Path -LiteralPath $dat)) { $silent = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' }
        elseif ((Base $exe) -match '^unins' -and (FileHas $exe 'Nullsoft')) { $silent = '/S' }
        else { $r.state = 'not_supported'; $r.why = $NoKnownSilent; return $r }
        $r.exe = $exe; $r.args = "$a $silent".Trim()
    }
    $r.cmd = ("`"$($r.exe)`" $($r.args)").Trim()
    return $r
}

function FileHas($p, $text) {
    try {
        $f = [IO.File]::OpenRead($p)
        try { $buf = New-Object byte[] (4MB); $n = $f.Read($buf, 0, $buf.Length) } finally { $f.Close() }
        $needle = [Text.Encoding]::ASCII.GetBytes($text)
        for ($i = 0; $i -le $n - $needle.Length; $i++) {
            if ($buf[$i] -ne $needle[0]) { continue }
            $j = 1; while ($j -lt $needle.Length -and $buf[$i + $j] -eq $needle[$j]) { $j++ }
            if ($j -eq $needle.Length) { return $true }
        }
    } catch { }
    return $false
}

function Names($paths) { $n = @($paths | ForEach-Object { Base $_ } | Sort-Object -Unique); return ,$n }

function Uninstall($in, $locs, $procs) {
    $u = UninstallFind $in $locs
    if ($u.state) { $out.state = $u.state; $out.detail = $u.why; return }
    $out.uninstall = $u.cmd
    if (-not "$($in.expect)" -or $u.cmd -cne "$($in.expect)") {
        $out.state = 'changed'
        $out.detail = "Not run: the uninstall command on this PC is now `"$($u.cmd)`", not the one that was checked. Check on the PC again."
        return
    }
    $pids = @($procs | ForEach-Object { [int]$_.ProcessId })
    $out.programs = Names @($procs | ForEach-Object { $_.ExecutablePath })
    if ($pids.Count) {
        foreach ($p in $pids) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 3   # let them end before the uninstaller removes their files
        $out.stopped = $pids.Count
        if ($in.notice) { & msg.exe '*' '/TIME:60' "$($in.notice)" 2>$null | Out-Null; $out.notice = ($LASTEXITCODE -eq 0) }
    }
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $u.exe; $psi.Arguments = $u.args; $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    try { $proc = [Diagnostics.Process]::Start($psi) }
    catch { $out.state = 'failed'; $out.detail = "The uninstaller could not run: $($_.Exception.Message)"; return }
    $o1 = $proc.StandardOutput.ReadToEndAsync(); $o2 = $proc.StandardError.ReadToEndAsync()
    if (-not $proc.WaitForExit(600000)) {
        try { $proc.Kill() } catch { }
        $out.state = 'failed'; $out.detail = 'The uninstaller did not finish in 10 minutes and was ended.'; return
    }
    $code = $proc.ExitCode; $out.exit_code = $code
    $null = $o1.Wait(10000); $null = $o2.Wait(10000)   # a program it started may keep its output open
    $text = (("$(if ($o1.IsCompleted) { $o1.Result }) $(if ($o2.IsCompleted) { $o2.Result })") -split '\s+' | Where-Object { $_ }) -join ' '
    if ($text.Length -gt 500) { $text = [char]0x2026 + $text.Substring($text.Length - 500) }
    $until = (Get-Date).AddSeconds($UninstSettle)
    while ($true) {
        $gone = -not (Test-Path -LiteralPath $u.path)
        $left = @(@(Running $locs | ForEach-Object { [int]$_.ProcessId }) +
            @($pids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }) | Select-Object -Unique).Count
        $files = 0; foreach ($l in $locs) { $files += (DirFiles $l).Length }   # DirFiles returns one array
        if (($gone -and -not $left -and -not $files) -or (Get-Date) -ge $until) { break }
        Start-Sleep -Seconds 5
    }
    if ($gone -and -not $left -and -not $files) {
        $out.state = 'done'; $out.detail = "Uninstalled (exit code $code)."
        if ($code -eq 3010) { $out.detail += ' Windows asks for a restart to finish.' }
    }
    elseif ($gone) {
        $out.state = 'partly'
        $out.detail = "Uninstalled (exit code $code), but $files program file(s) are left in its folder and $left of its programs still run."
    }
    else {
        $out.state = 'failed'; $out.detail = "The uninstaller ended with exit code $code, but it is still installed."
        if ($text) { $out.detail += " Output: $text" }
    }
}
$UninstSettle = 120

try {
    $in = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($CaivaIn)) | ConvertFrom-Json
    $out.privileged = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    $locs = @($in.locations | Where-Object { $_ })

    if ($in.kind -eq 'browser') {
        if (-not $out.privileged) { throw 'NEEDS_ADMIN' }
        $out.values = Browser $in
        $out.state = 'done'
        $out.detail = "Browser policy: $(@($out.values | Where-Object { $_.state -eq 'blocked' }).Count) of $(@($in.values).Count) blocked."
        throw 'DONE'
    }

    if ($in.kind -eq 'unkeep') {
        if (-not $out.privileged) { throw 'NEEDS_ADMIN' }
        $left = @(); $mine = @()
        foreach ($f in @($in.applied)) {
            # only files CAIVA changed inside the item's own recorded folders
            if (-not (Plain $f) -or -not @($locs | Where-Object { -not (LocWhy $_) -and (InLoc $f $_) }).Count) { continue }
            if ((Test-Path -LiteralPath $f) -and $f -match '^[A-Za-z]:\\') {
                $mine += $f
                & icacls.exe $f /remove:d '*S-1-1-0' | Out-Null
                if ($LASTEXITCODE -ne 0) { $left += $f }
            }
        }
        & netsh.exe advfirewall firewall delete rule name="$($in.rule)" | Out-Null
        $out.programs = Names $mine
        $out.applied = @($left)
        if ($left.Count) { $out.state = 'partly'; $out.detail = "$($left.Count) program file(s) could not be allowed to run again." }
        else { $out.state = 'done'; $out.detail = 'Allowed again: the network block and the deny-run entries CAIVA added were removed.' }
        throw 'DONE'
    }

    # every recorded folder must still be in this PC's software list, as recorded
    $keys = @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*')
    $keys += @(Get-ChildItem Registry::HKEY_USERS -ErrorAction SilentlyContinue |
            ForEach-Object { "Registry::$($_.Name)\Software\Microsoft\Windows\CurrentVersion\Uninstall\*" })
    $entries = @(Get-ItemProperty -Path $keys -ErrorAction SilentlyContinue |
            Where-Object { (Norm $_.DisplayName) -eq (Norm $in.name) -and (Norm $_.Publisher) -eq (Norm $in.publisher) })
    if (-not $locs.Count) { $out.state = 'changed'; throw 'NOLOC' }
    foreach ($l in $locs) {
        if (-not @($entries | Where-Object { $_.InstallLocation -and (Clean $_.InstallLocation) -ieq (Clean $l) }).Count) {
            $out.state = 'changed'
            $out.detail = "This PC's software list no longer shows it as recorded (removed, moved or updated). Nothing was done."
            throw 'DONE'
        }
    }
    foreach ($l in $locs) {
        $why = LocWhy $l
        if ($why) { $out.state = 'refused'; $out.detail = "Not done: $why."; throw 'DONE' }
    }
    $files = @(); foreach ($l in $locs) { $files += DirFiles $l }
    $files = [string[]]@($files | Select-Object -Unique); [Array]::Sort($files, [StringComparer]::Ordinal)
    $procs = @(Running $locs)

    if ($in.kind -eq 'preview') {
        $out.state = 'done'
        $out.files = @($files)
        $out.processes = @($procs | ForEach-Object { [ordered]@{ pid = [int]$_.ProcessId; path = $_.ExecutablePath } })
        $out.programs = Names (@($procs | ForEach-Object { $_.ExecutablePath }) + $files)
        $out.detail = "Stop would end $($procs.Count) running program(s); keep stopped would act on $($files.Count) program file(s). Nothing was changed."
        $u = UninstallFind $in $locs
        if ($u.state) { $out.uninstall_why = $u.why } else { $out.uninstall = $u.cmd }
        throw 'DONE'
    }
    if ($in.kind -eq 'uninstall') {
        if (-not $out.privileged) { throw 'NEEDS_ADMIN' }
        Uninstall $in $locs $procs
        throw 'DONE'
    }
    if ($in.kind -ne 'stop' -and $in.kind -ne 'keep') { $out.state = 'not_supported'; $out.detail = "Unknown action $($in.kind)."; throw 'DONE' }
    if (-not $out.privileged) { throw 'NEEDS_ADMIN' }

    # stop what runs from its folders (both kinds)
    $pids = @($procs | ForEach-Object { [int]$_.ProcessId })
    foreach ($p in $pids) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
    if ($pids.Count) { Start-Sleep -Seconds 3 }
    $still = @($pids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
    $out.stopped = $pids.Count - $still.Count
    $out.still_running = $still.Count
    $out.programs = Names @($procs | ForEach-Object { $_.ExecutablePath })
    if ($out.stopped -gt 0 -and $in.notice) {
        & msg.exe '*' '/TIME:60' "$($in.notice)" 2>$null | Out-Null
        $out.notice = ($LASTEXITCODE -eq 0)
    }

    if ($in.kind -eq 'stop') {
        if (-not $pids.Count) { $out.state = 'not_found'; $out.detail = 'Not running on this PC now.' }
        elseif ($still.Count) { $out.state = 'partly'; $out.detail = "$($still.Count) of $($pids.Count) programs are still running." }
        else { $out.state = 'done' }
        throw 'DONE'
    }

    # keep stopped: no network (one rule name per item, rebuilt each pass) and no right to run, on each exact file
    & netsh.exe advfirewall firewall delete rule name="$($in.rule)" | Out-Null
    $failed = @()
    foreach ($f in $files) {
        & netsh.exe advfirewall firewall add rule name="$($in.rule)" dir=out action=block program="$f" enable=yes | Out-Null
        $ok = ($LASTEXITCODE -eq 0)
        & icacls.exe $f /deny '*S-1-1-0:(X)' | Out-Null
        if (-not $ok -or $LASTEXITCODE -ne 0) { $failed += $f }
    }
    # files an earlier pass denied stay recorded (an update may have moved them) so allow again finds them all
    $prior = @($in.applied | Where-Object { $f = $_; $f -and (Plain $f) -and (Test-Path -LiteralPath $f) -and @($locs | Where-Object { InLoc $f $_ }).Count })
    $out.applied = [string[]]@(@($files) + $prior | Select-Object -Unique)
    $out.programs = Names (@($procs | ForEach-Object { $_.ExecutablePath }) + $files)
    if (-not $files.Count) { $out.state = 'not_found'; $out.detail = 'No program file found in its install folder.' }
    elseif ($failed.Count) { $out.state = 'partly'; $out.detail = "$($failed.Count) of $($files.Count) program files could not be kept from running." }
    else { $out.state = 'done'; $out.detail = "Stopped $($out.stopped); $($files.Count) program file(s) kept from running and from the network." }
    throw 'DONE'
}
catch {
    $m = "$($_.Exception.Message)"
    if ($m -eq 'NEEDS_ADMIN') {
        $out.state = 'needs_admin'
        $out.detail = 'The agentless login is not an administrator on this PC. Use an admin login for it in Discovery > Logins.'
    }
    elseif ($m -eq 'NOLOC') {
        $out.detail = 'This PC recorded no install folder for it, so nothing was done (CAIVA never acts on a name alone).'
    }
    elseif ($m -ne 'DONE') { $out.state = 'failed'; $out.detail = ('Failed on the PC: ' + $m).Substring(0, [Math]::Min(400, 18 + $m.Length)) }
}
'CAIVA_RESULT:' + ($out | ConvertTo-Json -Depth 4 -Compress)
