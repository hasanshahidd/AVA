$ErrorActionPreference='SilentlyContinue'
# CAIVA: an in-depth, read-only look at EVERY installed program (agent 1.3.6 or later and the credentialed WinRM scan run
# this same file). Per program: install facts, its executables (version, signature, signer), what of it runs now,
# the ports those processes listen on, its services, startup entries, scheduled tasks, the file types it opens,
# and its own folders (install, ProgramData, each user's AppData / dot-folder): what sits there and the contents of
# its small config files with every secret value replaced by ***. User documents are never read.
$clock=[Diagnostics.Stopwatch]::StartNew(); if(-not $budget){ $budget=150 }   # seconds (the scan sets less); past it a program gets its install facts only
$HKLM=[Microsoft.Win32.Registry]::LocalMachine; $HKU=[Microsoft.Win32.Registry]::Users
$sids=@($HKU.GetSubKeyNames() | Where-Object { $_ -match '^S-1-5-21-[\d-]+$' })
# --- what runs, listens, starts: read once
$procs=@(Get-Process | Where-Object { $_.Path } | ForEach-Object { [pscustomobject]@{name=$_.ProcessName; pid=$_.Id; path=[string]$_.Path} })
$listen=@{}; foreach($c in @(Get-NetTCPConnection -State Listen)){ $k=[int]$c.OwningProcess; if(-not $listen.ContainsKey($k)){ $listen[$k]=@() }; $listen[$k]+=[int]$c.LocalPort }
$svcs=@(Get-CimInstance Win32_Service | ForEach-Object { [pscustomobject]@{name=$_.Name; display=[string]$_.DisplayName; start_mode=[string]$_.StartMode; state=[string]$_.State; account=[string]$_.StartName; path=[string]$_.PathName} })
$runs=@()
function RunKey($root,$sub,$label){ $k=$root.OpenSubKey($sub); if(-not $k){return}; foreach($n in $k.GetValueNames()){ if($n){ $script:runs+=[pscustomobject]@{entry=$n; command=[string]$k.GetValue($n); key=$label} } }; $k.Close() }
RunKey $HKLM 'Software\Microsoft\Windows\CurrentVersion\Run' 'HKLM Run'
RunKey $HKLM 'Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run' 'HKLM Run (32-bit)'
foreach($s in $sids){ RunKey $HKU "$s\Software\Microsoft\Windows\CurrentVersion\Run" 'user Run' }
$tasks=@(Get-ScheduledTask | ForEach-Object { $t=$_; foreach($ac in @($t.Actions)){ if($ac.Execute){ [pscustomobject]@{name=$t.TaskName; state=[string]$t.State; command=[Environment]::ExpandEnvironmentVariables(([string]$ac.Execute).Trim('"') + ' ' + [string]$ac.Arguments)} } } })
# file types: .ext -> ProgId -> open command, straight from the registry API (the provider is ~100x slower here)
$assoc=@(); $cls=$HKLM.OpenSubKey('Software\Classes')
foreach($ext in $cls.GetSubKeyNames()){ if($ext -notmatch '^\.[A-Za-z0-9_-]{1,12}$'){continue}
  $ek=$cls.OpenSubKey($ext); $prog=[string]$ek.GetValue(''); $ek.Close(); if(-not $prog -or $prog -match '[\\*?\[\]]'){continue}
  $ck=$cls.OpenSubKey("$prog\shell\open\command"); if($ck){ $cmd=[string]$ck.GetValue(''); $ck.Close(); if($cmd){ $assoc+=[pscustomobject]@{ext=$ext; command=$cmd} } } }
# --- where a program keeps its data: ProgramData and every user profile's AppData / home, indexed by folder name
$homes=@(); $pl=$HKLM.OpenSubKey('SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList')
foreach($s in $pl.GetSubKeyNames()){ if($s -match '^S-1-5-21-'){ $h=[string]$pl.OpenSubKey($s).GetValue('ProfileImagePath'); if($h -and (Test-Path -LiteralPath $h)){ $homes+=$h } } }
$roots=@($env:ProgramData); foreach($h in $homes){ $roots+="$h\AppData\Roaming"; $roots+="$h\AppData\Local" }
$byName=@{}
foreach($r in $roots){ foreach($d in @([IO.Directory]::GetDirectories($r))){ $n=[IO.Path]::GetFileName($d).ToLower(); if(-not $byName.ContainsKey($n)){ $byName[$n]=@() }; $byName[$n]+=$d } }
foreach($h in $homes){ foreach($d in @([IO.Directory]::GetDirectories($h))){ $n=[IO.Path]::GetFileName($d).ToLower(); if($n.StartsWith('.') -and $n.Length -gt 2){ $n=$n.Substring(1); if(-not $byName.ContainsKey($n)){ $byName[$n]=@() }; $byName[$n]+=$d } } }
$generic='^(microsoft|windows|programs|common files|bin|app|apps|packages|temp|cache|data|users?|system|tools|inc|corporation|llc|ltd)$'
$cfgExt='^\.(json|ini|conf|cfg|config|xml|ya?ml|toml|properties|env|rc|policy|settings)$'
# secrets: key=value / "key": "value" whose key names a secret, PEM blocks, bearer tokens -> ***
$secretKV='(?im)(?<![\w:/.\-])((?:"|'')?[\w.\-]*(?:pass(?:word|wd)?|pwd|secret|token|api[_\-]?key|apikey|private[_\-]?key|access[_\-]?key|credential|auth|session|cookie|conn(?:ection)?[_\-]?string)[\w.\-]*(?:"|'')?\s*[:=]\s*)("[^"]*"|''[^'']*''|[^\s,;}<]+)'
function Redact([string]$t){
  $t=[regex]::Replace($t,'(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----','-----PRIVATE KEY ***-----')
  $t=[regex]::Replace($t,'(?i)(bearer\s+)[A-Za-z0-9._\-]{12,}','$1***')
  $t=[regex]::Replace($t,$secretKV,'$1"***"')
  $t=[regex]::Replace($t,'(?i)(://[^:/\s]+:)[^@\s]+@','$1***@')
  [regex]::Replace($t,'(?=[A-Za-z0-9+/_\-]*\d)(?=[A-Za-z0-9+/_\-]*[A-Za-z])[A-Za-z0-9+/_\-]{40,}={0,2}','***') }      # any long opaque string (keys, tokens, blobs)
$noise='(?i)(VisualElementsManifest|AppxManifest|ThinAppX|FileSystemMetadata|_icd\.json$|languagepacks\.json$)'   # installer/shell boilerplate, says nothing
# files never opened, only listed: anything named like a secret store, a cache or a history
$noRead='(?i)(cred|secret|token|passw|auth|cookie|session|key|cache|history|\.env$|\.pem$|\.pfx$|\.p12$|wallet|vault)'
# a small config file's text, every secret value masked; null for anything else
function CfgOf($fi,[string]$label){ $sz=[int64]$fi.Length
  if($fi.Extension -notmatch $cfgExt -or $fi.Name -match $noRead -or $fi.Name -match $noise -or $sz -le 0 -or $sz -gt 65536){ return $null }
  $txt=[IO.File]::ReadAllText($fi.FullName); if($txt.Length -gt 3000){ $txt=$txt.Substring(0,3000)+"`n…" }
  [pscustomobject]@{file=$label; size_kb=[int]($sz/1KB); modified=$fi.LastWriteTime.ToString('yyyy-MM-dd'); text=(Redact $txt)} }
function Folder([string]$d,[string]$kind){
  $items=@(); $cfg=@(); $n=0; $bytes=0
  foreach($e in @([IO.Directory]::EnumerateFileSystemEntries($d))){ $n++; if($n -gt 400){break}
    $fi=Get-Item -LiteralPath $e -Force; if(-not $fi){continue}
    $isDir=$fi.PSIsContainer; $sz=$(if($isDir){0}else{[int64]$fi.Length}); $bytes+=$sz
    if($items.Count -lt 25){ $items+=[pscustomobject]@{name=$fi.Name; dir=$isDir; size_kb=[int]($sz/1KB); modified=$fi.LastWriteTime.ToString('yyyy-MM-dd')} }
    if(-not $isDir -and $cfg.Count -lt 4){ $c=CfgOf $fi $fi.Name; if($c){ $cfg+=$c } } }
  # settings often sit one level down (VS Code User\settings.json, conf\, config\, etc\)
  foreach($sd in @([IO.Directory]::GetDirectories($d) | Where-Object { [IO.Path]::GetFileName($_) -match '(?i)^(user|config|conf|settings|etc|default|profiles?)$' })){
    foreach($e in @([IO.Directory]::GetFiles($sd) | Select-Object -First 60)){ if($cfg.Count -ge 4){break}
      $fi=Get-Item -LiteralPath $e -Force; $c=CfgOf $fi ([IO.Path]::GetFileName($sd)+'\'+$fi.Name); if($c){ $cfg+=$c } } }
  [pscustomobject]@{path=$d; kind=$kind; entries=$n; size_kb=[int]($bytes/1KB); items=$items; configs=$cfg} }
Add-Type -AssemblyName System.Drawing
function Icon([string]$f){
  if(-not $f -or -not [IO.File]::Exists($f)){ return $null }
  # an .ico (MSI ProductIcon files often have no extension) is read as an icon; anything else gives its own icon
  $ic=$null; if($f -notmatch '\.exe$'){ try{ $ic=New-Object Drawing.Icon($f, 32, 32) }catch{} }; if(-not $ic -and $f -match '\.exe$'){ $ic=[Drawing.Icon]::ExtractAssociatedIcon($f) }; if(-not $ic){ return $null }
  $ms=New-Object IO.MemoryStream; $bm=$ic.ToBitmap(); $bm.Save($ms,[Drawing.Imaging.ImageFormat]::Png); $bm.Dispose(); $ic.Dispose()
  if($ms.Length -gt 32768){ return $null }; [Convert]::ToBase64String($ms.ToArray()) }
function Has($s){ $s -and ([string]$s).IndexOf($script:pre,[StringComparison]::OrdinalIgnoreCase) -ge 0 }
function Clean([string]$s){ ($s -replace '\(.*?\)','' -replace '\s+v?\d[\d.]*.*$','' -replace ',?\s+(inc\.?|llc|ltd\.?|corporation|corp\.?|gmbh|s\.a\.)$','').Trim() }
# Windows Installer keeps each product's icon file: ProductName -> ProductIcon
$msiIcon=@{}; $ip=$HKLM.OpenSubKey('SOFTWARE\Classes\Installer\Products')
if($ip){ foreach($c in $ip.GetSubKeyNames()){ $k=$ip.OpenSubKey($c); $pn=[string]$k.GetValue('ProductName'); $pi=[string]$k.GetValue('ProductIcon'); $k.Close(); if($pn -and $pi){ $msiIcon[$pn.ToLower()]=$pi } } }
# --- every program, once
$keys=@(@{h=$HKLM;p='Software\Microsoft\Windows\CurrentVersion\Uninstall';a='64-bit';s='machine'},@{h=$HKLM;p='Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall';a='32-bit';s='machine'})
foreach($s in $sids){ $keys+=@{h=$HKU;p="$s\Software\Microsoft\Windows\CurrentVersion\Uninstall";a='';s='per-user'} }
$sigs=@{}; $out=@(); $seen=@{}
# a program's family = its first two words ("python 3.12.10", "microsoft visual"); the families of real (non-component) programs
function Fam([string]$n){ (($n.ToLower() -split '\s+') | Select-Object -First 2) -join ' ' }
$fams=@{}; $parts=@{}
foreach($k in $keys){ $root=$k.h.OpenSubKey($k.p); if(-not $root){continue}
  foreach($sub in $root.GetSubKeyNames()){ $r=$root.OpenSubKey($sub); if($r){ $n=[string]$r.GetValue('DisplayName'); if($n -and $r.GetValue('SystemComponent') -ne 1){ $fams[(Fam $n)]=1 }; $r.Close() } }; $root.Close() }
foreach($k in $keys){ $root=$k.h.OpenSubKey($k.p); if(-not $root){continue}
 foreach($sub in $root.GetSubKeyNames()){ $r=$root.OpenSubKey($sub); if(-not $r){continue}
  $name=[string]$r.GetValue('DisplayName'); if(-not $name -or $r.GetValue('ParentKeyName')){ $r.Close(); continue }
  # a "system component" with no folder or icon of its own, of a family a real program has, is that program's installer part
  # (Python's MSI pieces, VC++ runtime halves): listed under it as a component. Any other (WSL, WebView2, MariaDB) is read as a program.
  if($r.GetValue('SystemComponent') -eq 1 -and -not $r.GetValue('InstallLocation') -and -not $r.GetValue('DisplayIcon') -and $fams.ContainsKey((Fam $name))){
    $parts[$name]=1; $r.Close(); continue }
  $ver=[string]$r.GetValue('DisplayVersion'); $id="$name|$ver"; if($seen.ContainsKey($id)){ $r.Close(); continue }; $seen[$id]=1
  $dir=[string]$r.GetValue('InstallLocation'); $icon=[string]$r.GetValue('DisplayIcon'); $un=[string]$r.GetValue('UninstallString')
  if(-not $dir -and $icon){ $ic=($icon -split ',')[0].Trim().Trim('"'); if($ic -match '\.exe$'){ $dir=Split-Path $ic -Parent } }
  if(-not $dir -and $un -match '^"?([A-Za-z]:\\[^"]+)\\[^\\"]+\.exe'){ $dir=$matches[1] }
  $dir=([string]$dir).Trim().Trim('"').TrimEnd('\')
  # a folder too broad to be this program's own (a drive, Windows, an installer cache) is not used
  if($dir -and ($dir.Split('\').Count -lt 3 -or $dir -match '\\Windows(\\|$)|\\Installer(\\|$)|\\Package Cache(\\|$)|\\Common Files$|\\Program Files( \(x86\))?$')){ $dir='' }
  if($dir -and -not [IO.Directory]::Exists($dir)){ $dir='' }
  $pub=[string]$r.GetValue('Publisher')
  $o=[ordered]@{name=$name; version=$ver; publisher=$pub; install_location=$dir; install_date=[string]$r.GetValue('InstallDate'); scope=$k.s; architecture=$k.a;
    size_kb=[string]$r.GetValue('EstimatedSize'); uninstall=$un; installer=$(if($r.GetValue('WindowsInstaller') -eq 1){'Windows Installer (MSI)'}else{'setup program'});
    url=[string]$r.GetValue('URLInfoAbout'); help=[string]$r.GetValue('HelpLink'); update_url=[string]$r.GetValue('URLUpdateInfo'); contact=[string]$r.GetValue('Contact')}
  $r.Close()
  if($clock.Elapsed.TotalSeconds -gt $budget){ $o.partial=$true; $out+=[pscustomobject]$o; continue }
  if($dir){
    $script:pre=$dir+'\'
    $exes=@([IO.Directory]::GetFiles($dir,'*.exe')); if($exes.Count -lt 3){ foreach($sd in @([IO.Directory]::GetDirectories($dir))){ $exes+=@([IO.Directory]::GetFiles($sd,'*.exe')); if($exes.Count -ge 6){break} } }
    $o.files=@($exes | Select-Object -First 4 | ForEach-Object { $f=Get-Item -LiteralPath $_
      if(-not $sigs.ContainsKey($_)){ $sigs[$_]=Get-AuthenticodeSignature -LiteralPath $_ }; $sig=$sigs[$_]
      [pscustomobject]@{file=$_.Substring($dir.Length+1); version=[string]$f.VersionInfo.FileVersion; product=[string]$f.VersionInfo.ProductName; company=[string]$f.VersionInfo.CompanyName; description=[string]$f.VersionInfo.FileDescription; signature=[string]$sig.Status; signer=[string]$sig.SignerCertificate.Subject; size_kb=[int]($f.Length/1KB); modified=$f.LastWriteTime.ToString('yyyy-MM-dd')} })
    $mine=@($procs | Where-Object { $_.path.StartsWith($script:pre,[StringComparison]::OrdinalIgnoreCase) })
    $o.running=@($mine | Select-Object name,pid,path)
    $o.ports=@($mine | ForEach-Object { $listen[[int]$_.pid] } | Where-Object {$_} | Sort-Object -Unique)
    $o.services=@($svcs | Where-Object { Has $_.path } | Select-Object name,display,start_mode,state,account)
    $o.autostart=@($runs | Where-Object { Has $_.command })
    $o.tasks=@($tasks | Where-Object { Has $_.command } | Select-Object name,state,command)
    $o.file_types=@($assoc | Where-Object { Has $_.command } | ForEach-Object { $_.ext } | Sort-Object -Unique)
  }
  # its folders: the install folder plus data folders named after it (its folder name, its name, publisher\name)
  # ...and its main programs' names: many keep their data under the exe's name (Code.exe -> %APPDATA%\Code, Cursor, Postman, Slack)
  $cands=@(); if($dir){ $cands+=[IO.Path]::GetFileName($dir); $cands+=@($exes | Where-Object { $_ -notmatch '(?i)\\(unins\w*|uninstall\w*|setup|update\w*|crash\w*|helper\w*)\.exe$' } | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_) } | Where-Object { $_.Length -ge 3 }) }; $cands+=(Clean $name); $cands=@($cands | Where-Object { $_ -and $_.ToLower() -notmatch $generic } | ForEach-Object { $_.ToLower() } | Sort-Object -Unique)
  $pubC=(Clean $pub).ToLower()
  $dirs=@(); if($dir){ $dirs+=@{d=$dir;k='install'} }
  foreach($c in $cands){ foreach($d in @($byName[$c])){ if($d){ $dirs+=@{d=$d;k='data'} } }
    if($pubC -and $byName.ContainsKey($pubC)){ foreach($pd in $byName[$pubC]){ $x=Join-Path $pd $c; if([IO.Directory]::Exists($x)){ $dirs+=@{d=$x;k='data'} } } } }
  # its own icon: DisplayIcon, the MSI ProductIcon, its first exe, any exe/ico in its install or data folders
  $cand=@((($icon -split ',')[0]).Trim().Trim('"'), $msiIcon[$name.ToLower()])
  if($o.files){ $cand+=(Join-Path $dir $o.files[0].file) }
  foreach($fd in @($dirs | ForEach-Object { $_.d })){ $cand+=@([IO.Directory]::GetFiles($fd,'*.exe') | Select-Object -First 2); $cand+=@([IO.Directory]::GetFiles($fd,'*.ico') | Select-Object -First 1) }
  foreach($cf in $cand){ if($cf -and ($cf -match '\.(exe|ico)$' -or $cf -match '\\Installer\\') -and $cf -notmatch '(?i)\\(unins\w*|uninstall\w*|setup|update)\.exe$'){ $o.icon=Icon $cf; if($o.icon){ break } } }
  $o.folders=@($dirs | Group-Object { $_.d.ToLower() } | Select-Object -First 6 | ForEach-Object { Folder $_.Group[0].d $_.Group[0].k })
  $out+=[pscustomobject]$o } ; $root.Close() }
# each part goes under the program whose name shares the most leading words with it (VC++ 2022 parts under the 2022 redistributable)
function Shared([string]$a,[string]$b){ $x=$a.ToLower() -split '\s+'; $y=$b.ToLower() -split '\s+'; $i=0; while($i -lt $x.Count -and $i -lt $y.Count -and $x[$i] -eq $y[$i]){ $i++ }; $i }
$under=@{}; foreach($pn in $parts.Keys){ $best=$null; $bn=1; $pv=$(if($pn -match '(\d+(\.\d+){2,})\s*$'){ $matches[1] }else{ '' }); foreach($x in $out){ $m=Shared $pn $x.name; if($pv -and ($x.version -eq $pv -or $x.name.EndsWith($pv))){ $m+=10 }; if($m -gt $bn){ $bn=$m; $best=$x.name } }; if($best){ $under[$best]=@($under[$best])+$pn } }
foreach($x in $out){ if($under.ContainsKey($x.name)){ $x | Add-Member -NotePropertyName components -NotePropertyValue @($under[$x.name] | Where-Object {$_} | Sort-Object) } }
ConvertTo-Json -InputObject @($out) -Depth 5 -Compress
