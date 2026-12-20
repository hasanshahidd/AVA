// AI Discovery (F2): the OS agent's AI sweep, run on the hourly report path only.
//
// Matches this host against the server's AI catalogue (GET /api/agents/ai-catalogue, cached
// next to the agent state) and reports one item per catalogue key with its users:
//
//	installs        Windows HKLM + loaded HKEY_USERS\S-1-5-21-* uninstall keys + Appx (all users);
//	                macOS /Applications + ~/Applications bundles; Linux dpkg/rpm names from software()
//	processes       running processes matching the catalogue (owner = user)
//	listen          the matched processes' TCP listen sockets WITH their bind address
//	models          Ollama /api/tags + LM Studio /v1/models on 127.0.0.1 only; model files (name + size
//	                + root label) under the catalogue's model dirs; Ollama manifest names
//	python libs     dist-info / egg-info directory names in site-packages (no interpreter is run)
//	mcp_servers     Claude Desktop / Cursor / Windsurf / VS Code / Claude Code MCP configs: server name,
//	                command base name and bare package only
//	gpu             nvidia-smi GPUs + compute-process names
//
// The "ai" block is sent only when the sweep really ran: no catalogue (fresh nor cached), AI
// Discovery off for the tenant, a core collector failing, or the 90 s cap expiring all send NO
// block, because the server reads a present list (even empty) as a full collection and counts
// every unseen item as missed.
package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"os/user"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"avaagent/collectors"
)

// Sweep bounds. Model walks are per root: time, depth below the root, files kept, directory entries
// visited (pathological trees). MCP configs up to 8 MiB (~/.claude.json grows with history).
const (
	aiSweepTimeout   = 90 * time.Second
	aiWalkBudget     = 20 * time.Second
	aiMaxDepth       = 4
	aiMaxModelFiles  = 200
	aiMaxWalkEntries = 20000
	aiMaxMCPFile     = 8 << 20
	aiMaxSitePkgs    = 32
	aiMaxAPIPorts    = 4
	aiHTTPTimeout    = 3 * time.Second
	aiMaxListen      = 32
	aiMaxModels      = 100
)

// aiGenericProc: catalogue process names other software also uses; never enough on their own.
var aiGenericProc = map[string]bool{"server": true, "chat": true, "app": true, "main": true}

// collectAI is the report's "ai" block, or nil (JSON null = "did not collect") when the sweep did not run.
func collectAI(apiToken string, pkgs []sw) (block map[string]any) {
	defer func() {
		if r := recover(); r != nil {
			fmt.Fprintln(os.Stderr, "AI sweep: panic, no ai block sent:", r)
			block = nil
		}
	}()
	ctx, cancel := context.WithTimeout(context.Background(), aiSweepTimeout)
	defer cancel()
	cat := aiLoadCatalogue(ctx, apiToken)
	if !cat.On() {
		return nil
	}
	b, err := aiSweep(ctx, cat, pkgs)
	if err != nil {
		fmt.Fprintln(os.Stderr, "AI sweep: no ai block sent:", err)
		return nil
	}
	return b
}

// ─── catalogue ───────────────────────────────────────────────────────────────

func aiCataloguePath() string { return filepath.Join(filepath.Dir(statePath()), "ai-catalogue.json") }

// aiLoadCatalogue fetches the catalogue and caches it; offline or on a server error it uses the cache.
func aiLoadCatalogue(ctx context.Context, apiToken string) *collectors.AICatalogue {
	if b, err := aiFetchCatalogue(ctx, apiToken); err == nil {
		if c, err := collectors.ParseCatalogue(b); err == nil {
			_ = os.MkdirAll(filepath.Dir(aiCataloguePath()), 0o700)
			_ = os.WriteFile(aiCataloguePath(), b, 0o600)
			return c
		}
	}
	b, err := os.ReadFile(aiCataloguePath())
	if err != nil {
		return nil
	}
	c, err := collectors.ParseCatalogue(b)
	if err != nil {
		return nil
	}
	return c
}

// aiFetchCatalogue is get() with a context (the shared client's 180 s timeout would outlive the sweep cap).
func aiFetchCatalogue(ctx context.Context, apiToken string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "GET", base()+"/api/agents/ai-catalogue", nil)
	if err != nil {
		return nil, err
	}
	if t := os.Getenv("AVA_TENANT"); t != "" {
		req.Header.Set("X-Tenant-Slug", t)
	}
	req.Header.Set("Authorization", "Bearer "+apiToken)
	resp, err := httpc.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, fmt.Errorf("ai-catalogue: HTTP %d", resp.StatusCode)
	}
	return io.ReadAll(io.LimitReader(resp.Body, 4<<20))
}

// ─── catalogue index (paths expanded for this host's user profiles) ───────────

type aiHome struct{ User, Dir string }

type aiPath struct{ Path, User, Home string }

type aiOwned struct {
	key string
	aiPath
	exts []string
}

type aiIndex struct {
	goos         string
	byKey        map[string]*collectors.AIEntry
	match        *collectors.AIMatcher
	procs        map[string][]string // ProcName -> keys
	locs         map[string][]string // key -> install locations (lower case, forward slashes)
	pip          map[string][]string // PipName -> keys
	installPaths []aiOwned
	mcpFiles     []aiOwned
	modelRoots   []aiOwned
}

func aiOSKey(goos string) string {
	switch goos {
	case "windows":
		return "win"
	case "darwin":
		return "mac"
	}
	return "linux"
}

func newAIIndex(cat *collectors.AICatalogue, goos string, homes []aiHome) *aiIndex {
	x := &aiIndex{goos: goos, byKey: map[string]*collectors.AIEntry{}, match: collectors.NewAIMatcher(cat.Entries),
		procs: map[string][]string{}, locs: map[string][]string{}, pip: map[string][]string{}}
	osk := aiOSKey(goos)
	for i := range cat.Entries {
		e := &cat.Entries[i]
		if e.Key == "" || x.byKey[e.Key] != nil {
			continue
		}
		x.byKey[e.Key] = e
		for _, p := range e.Procs {
			if n := collectors.ProcName(p); n != "" && !aiHasStr(x.procs[n], e.Key) {
				x.procs[n] = append(x.procs[n], e.Key)
			}
		}
		for _, p := range e.Pip {
			if n := collectors.PipName(p); n != "" && !aiHasStr(x.pip[n], e.Key) {
				x.pip[n] = append(x.pip[n], e.Key)
			}
		}
		for _, p := range e.Paths[osk] {
			for _, ap := range aiExpand(goos, p, homes) {
				x.installPaths = append(x.installPaths, aiOwned{key: e.Key, aiPath: ap})
				loc := filepath.Dir(ap.Path)
				if strings.HasSuffix(strings.ToLower(ap.Path), ".app") {
					loc = ap.Path // a macOS bundle: its executables live inside it
				}
				x.locs[e.Key] = append(x.locs[e.Key], aiNormPath(loc))
			}
		}
	}
	x.mcpFiles = x.owners(cat.Entries, homes, func(e *collectors.AIEntry) []string { return e.MCPPaths[osk] })
	x.modelRoots = x.owners(cat.Entries, homes, func(e *collectors.AIEntry) []string { return e.ModelDirs[osk] })
	return x
}

// owners expands every entry's paths; a path listed by several entries belongs to the generic entry
// (model_file / mcp_config) when there is one, else the first: the VS Code mcp.json is not proof of
// GitHub Copilot, and the shared Hugging Face cache is not proof of vLLM.
func (x *aiIndex) owners(entries []collectors.AIEntry, homes []aiHome, pick func(*collectors.AIEntry) []string) []aiOwned {
	var out []aiOwned
	at := map[string]int{}
	for i := range entries {
		e := &entries[i]
		if x.byKey[e.Key] != e {
			continue
		}
		for _, p := range pick(e) {
			for _, ap := range aiExpand(x.goos, p, homes) {
				o := aiOwned{key: e.Key, aiPath: ap, exts: e.ModelExt}
				k := aiNormPath(ap.Path)
				j, seen := at[k]
				switch {
				case !seen:
					at[k] = len(out)
					out = append(out, o)
				case aiGenericCategory(e.Category) && !aiGenericCategory(x.byKey[out[j].key].Category):
					out[j] = o
				}
			}
		}
	}
	return out
}

func aiGenericCategory(c string) bool { return c == "model_file" || c == "mcp_config" }

// aiExpand turns one catalogue path into concrete paths: per user profile for ~ and
// %USERPROFILE% / %APPDATA% / %LOCALAPPDATA%, machine-wide otherwise. Unknown %VARS% are skipped.
func aiExpand(goos, p string, homes []aiHome) []aiPath {
	var out []aiPath
	if goos == "windows" {
		up := strings.ToUpper(p)
		for _, v := range []struct{ tok, sub string }{
			{"%USERPROFILE%", ""}, {"%APPDATA%", `AppData\Roaming`}, {"%LOCALAPPDATA%", `AppData\Local`},
		} {
			if strings.HasPrefix(up, v.tok) {
				for _, h := range homes {
					out = append(out, aiPath{Path: filepath.Join(h.Dir, v.sub, p[len(v.tok):]), User: h.User, Home: h.Dir})
				}
				return out
			}
		}
		if strings.Contains(p, "%") {
			return nil
		}
		return []aiPath{{Path: p}}
	}
	if p == "~" || strings.HasPrefix(p, "~/") {
		for _, h := range homes {
			out = append(out, aiPath{Path: filepath.Join(h.Dir, p[1:]), User: h.User, Home: h.Dir})
		}
		return out
	}
	return []aiPath{{Path: p}}
}

func aiNormPath(p string) string { return strings.TrimRight(strings.ToLower(filepath.ToSlash(p)), "/") }

// aiHomes lists the user profiles (name = profile folder name): the Users folder plus every profile Windows knows
// (ProfileList: other drives, moved profiles); on Linux / macOS /home/*, /Users/*, the passwd homes (uid 1000+) and
// domain folders (/home/CORP/alice: a /home entry holding only folders). Mirror of the agentless list scripts.
func aiHomes(goos string) []aiHome {
	var dirs []string
	var out []aiHome
	switch goos {
	case "windows":
		sd := os.Getenv("SystemDrive")
		if sd == "" {
			sd = "C:"
		}
		dirs = append(aiSubdirs(sd+`\Users`), aiWinProfiles()...)
	case "darwin":
		out = []aiHome{{User: "root", Dir: "/var/root"}}
		dirs = aiSubdirs("/Users")
	default:
		out = []aiHome{{User: "root", Dir: "/root"}}
		for _, d := range aiSubdirs("/home") {
			dirs = append(dirs, d)
			if aiOnlyFolders(d) {
				dirs = append(dirs, aiSubdirs(d)...)
			}
		}
		dirs = append(dirs, aiPasswdHomes("/etc/passwd")...)
	}
	skip := map[string]bool{"public": true, "default": true, "default user": true, "all users": true,
		"shared": true, "defaultapppool": true, "guest": true}
	seen := map[string]bool{}
	for _, h := range out {
		seen[aiNormPath(h.Dir)] = true
	}
	for _, full := range dirs {
		name := filepath.Base(full)
		if seen[aiNormPath(full)] || skip[strings.ToLower(name)] || strings.HasPrefix(name, ".") || len(out) >= 500 {
			continue
		}
		if st, err := os.Stat(full); err == nil && st.IsDir() { // follows a linked home (/home/x -> /data/x)
			seen[aiNormPath(full)] = true
			out = append(out, aiHome{User: name, Dir: full})
		}
	}
	return out
}

func aiSubdirs(root string) []string {
	ents, _ := os.ReadDir(root)
	var out []string
	for _, e := range ents {
		out = append(out, filepath.Join(root, e.Name()))
	}
	return out
}

// aiOnlyFolders: a /home entry with no dot files is a domain folder (/home/CORP/alice), not a home.
func aiOnlyFolders(dir string) bool {
	ents, err := os.ReadDir(dir)
	if err != nil || len(ents) == 0 {
		return false
	}
	for _, e := range ents {
		if strings.HasPrefix(e.Name(), ".") || !e.IsDir() {
			return false
		}
	}
	return true
}

// aiPasswdHomes: the home folders of real accounts (uid 1000-65533) in a passwd file.
func aiPasswdHomes(path string) []string {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	var out []string
	for _, line := range strings.Split(string(b), "\n") {
		f := strings.Split(line, ":")
		if len(f) < 7 {
			continue
		}
		uid, err := strconv.Atoi(f[2])
		if err != nil || uid < 1000 || uid >= 65534 {
			continue
		}
		if h := f[5]; strings.HasPrefix(h, "/") && h != "/" && h != "/nonexistent" && h != "/var/empty" {
			out = append(out, h)
		}
	}
	return out
}

// procKeys: the catalogue keys a running process is. A name shared by several products, or a
// generic one, counts only when the executable sits in the product's install location or its path
// names the product; otherwise the process is not counted (no guessing).
func (x *aiIndex) procKeys(p collectors.AIProc) []string {
	exe := aiNormPath(p.Path)
	var out []string
	for _, n := range aiUniq(collectors.ProcName(p.Name), collectors.ProcName(p.Path)) {
		cands := x.procs[n]
		var hit []string
		for _, k := range cands {
			for _, loc := range x.locs[k] {
				if exe != "" && strings.HasPrefix(exe, loc+"/") {
					hit = append(hit, k)
					break
				}
			}
		}
		if len(hit) == 0 && len(cands) == 1 && !aiGenericName(n) {
			hit = cands
		}
		if len(hit) == 0 {
			for _, k := range cands {
				if x.pathNames(exe, k) {
					hit = append(hit, k)
				}
			}
		}
		for _, k := range hit {
			if !aiHasStr(out, k) {
				out = append(out, k)
			}
		}
	}
	return out
}

func aiGenericName(n string) bool { return len(n) < 4 || aiGenericProc[n] }

// pathNames: a folder of the executable's path is the product (key or name) or contains one of its needles.
func (x *aiIndex) pathNames(exe, key string) bool {
	e := x.byKey[key]
	if exe == "" || e == nil {
		return false
	}
	segs := strings.Split(exe, "/")
	for _, s := range segs[:len(segs)-1] {
		s = strings.TrimSuffix(s, ".app")
		if s == key || s == strings.ToLower(e.Name) {
			return true
		}
		for _, n := range e.Needles {
			if n = strings.ToLower(n); n != "" && strings.Contains(s, n) {
				return true
			}
		}
	}
	return false
}

// detectable: whether "no matching process" can be told apart from "cannot tell" for this key.
func (x *aiIndex) detectable(key string) bool {
	e := x.byKey[key]
	if e == nil || len(e.Procs) == 0 {
		return false
	}
	if len(x.locs[key]) > 0 {
		return true
	}
	for _, p := range e.Procs {
		n := collectors.ProcName(p)
		if len(x.procs[n]) == 1 && !aiGenericName(n) {
			return true
		}
	}
	return false
}

// ─── the sweep ───────────────────────────────────────────────────────────────

type aiFound struct {
	key, user, version string
	models             []collectors.AIModel
	mcp                []collectors.AIMCPServer
}

type aiRaw struct {
	procs      []collectors.AIProc
	listens    []collectors.AIListen
	installs   []collectors.AIInstall
	gpus       []collectors.AIGPU
	found      []aiFound
	procErr    error
	listenErr  error
	installErr error
	gpuErr     error
}

// coreErr: the first failure that makes this collection partial (GPU and file reads are not core:
// a missing nvidia-smi or an unreadable folder is "nothing there", not a failed sweep). A port list that
// could not be read (no ss or netstat) does not cost the other results: withNotes tells the server.
func (r *aiRaw) coreErr() error {
	for _, err := range []error{r.procErr, r.installErr} {
		if err != nil {
			return err
		}
	}
	return nil
}

// withNotes marks what this sweep could not read, so the server keeps the ports it already knows.
func (r *aiRaw) withNotes(block map[string]any) map[string]any {
	if r.listenErr != nil {
		block["listen_error"] = r.listenErr.Error()
	}
	return block
}

func aiSweep(ctx context.Context, cat *collectors.AICatalogue, pkgs []sw) (map[string]any, error) {
	goos := runtime.GOOS
	homes := aiHomes(goos)
	idx := newAIIndex(cat, goos, homes)
	raw := &aiRaw{}
	var wg sync.WaitGroup
	aiGo(&wg, &raw.procErr, func() (err error) { raw.procs, err = aiProcesses(ctx, goos); return })
	aiGo(&wg, &raw.listenErr, func() (err error) { raw.listens, err = aiListens(ctx, goos); return })
	aiGo(&wg, &raw.installErr, func() (err error) { raw.installs, err = aiInstalls(ctx, goos, homes, idx); return })
	aiGo(&wg, &raw.gpuErr, func() (err error) { raw.gpus, err = aiGPUs(ctx, goos); return })
	raw.found = aiFiles(ctx, idx, homes)
	wg.Wait()
	for _, sp := range aiVenvSitePackages(goos, raw.procs) {
		raw.found = append(raw.found, aiReadSitePkgs(idx, sp)...)
	}
	if err := raw.coreErr(); err != nil {
		return nil, err
	}
	accs := aiAttribute(idx, raw, pkgs)
	aiProbeAPIs(ctx, idx, accs, raw.listens)
	aiAttachListens(accs, raw.listens)
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("sweep did not finish within %s: %w", aiSweepTimeout, err)
	}
	return raw.withNotes(aiPayload(idx, accs, raw.gpus)), nil
}

// aiGo runs f in a goroutine; a panic becomes its error, so a crashed collector is never "found nothing".
func aiGo(wg *sync.WaitGroup, errp *error, f func() error) {
	wg.Add(1)
	go func() {
		defer wg.Done()
		defer func() {
			if r := recover(); r != nil {
				*errp = fmt.Errorf("panic: %v", r)
			}
		}()
		*errp = f()
	}()
}

// aiBudget: max, or less when the sweep's deadline is closer.
func aiBudget(ctx context.Context, max time.Duration) time.Duration {
	if dl, ok := ctx.Deadline(); ok {
		if left := time.Until(dl); left < max {
			max = left
		}
	}
	if max < 100*time.Millisecond {
		max = 100 * time.Millisecond
	}
	return max
}

// ─── processes ───────────────────────────────────────────────────────────────

const aiWinProcsPS = `$ErrorActionPreference='SilentlyContinue'
try { $ps=@(Get-Process -IncludeUserName) } catch { $ps=@() }
if ($ps.Count -eq 0) { $ps=@(Get-Process) }
foreach ($p in $ps) { "$($p.Id)|$($p.ProcessName)|$($p.UserName)|$($p.Path)" }`

func aiProcesses(ctx context.Context, goos string) ([]collectors.AIProc, error) {
	var ps []collectors.AIProc
	switch goos {
	case "windows":
		out, err := collectors.PowerShell(aiBudget(ctx, 30*time.Second), nil, aiWinProcsPS)
		if err != nil {
			return nil, fmt.Errorf("process list: %w", err)
		}
		ps = collectors.ParseWinProcs(out)
	case "darwin":
		out, err := collectors.Exec(aiBudget(ctx, 20*time.Second), nil, "ps", "-axo", "pid=,user=,comm=")
		if err != nil {
			return nil, fmt.Errorf("process list: %w", err)
		}
		ps = collectors.ParsePsProcs(out)
	default:
		ps = aiLinuxProcs()
	}
	if len(ps) == 0 {
		return nil, errors.New("process list: empty")
	}
	return ps, nil
}

// aiLinuxProcs reads /proc: comm, the exe link and the owner's uid (no file contents beyond those).
func aiLinuxProcs() []collectors.AIProc {
	ents, err := os.ReadDir("/proc")
	if err != nil {
		return nil
	}
	names := map[string]string{}
	var out []collectors.AIProc
	for _, e := range ents {
		pid, err := strconv.Atoi(e.Name())
		if err != nil {
			continue
		}
		dir := "/proc/" + e.Name()
		exe, _ := os.Readlink(dir + "/exe")
		exe = strings.TrimSuffix(exe, " (deleted)")
		comm, _ := os.ReadFile(dir + "/comm")
		name := strings.TrimSpace(string(comm))
		if name == "" && exe != "" {
			name = filepath.Base(exe)
		}
		if name == "" {
			continue
		}
		out = append(out, collectors.AIProc{PID: pid, Name: name, User: aiProcUser(dir, names), Path: exe})
	}
	return out
}

func aiProcUser(dir string, names map[string]string) string {
	st, err := os.ReadFile(dir + "/status")
	if err != nil {
		return ""
	}
	for _, line := range strings.Split(string(st), "\n") {
		if !strings.HasPrefix(line, "Uid:") {
			continue
		}
		f := strings.Fields(line)
		if len(f) < 2 {
			return ""
		}
		if n, ok := names[f[1]]; ok {
			return n
		}
		n := f[1]
		if u, err := user.LookupId(f[1]); err == nil && u.Username != "" {
			n = u.Username
		}
		names[f[1]] = n
		return n
	}
	return ""
}

// ─── listening sockets ───────────────────────────────────────────────────────

func aiListens(ctx context.Context, goos string) ([]collectors.AIListen, error) {
	switch goos {
	case "windows":
		out, err := collectors.PowerShell(aiBudget(ctx, 30*time.Second), nil,
			`Get-NetTCPConnection -State Listen -ErrorAction Stop | ForEach-Object { "$($_.LocalAddress)|$($_.LocalPort)|$($_.OwningProcess)" }`)
		if err != nil {
			return nil, fmt.Errorf("listen list: %w", err)
		}
		return collectors.ParseWinListen(out), nil
	case "darwin":
		// Combined: lsof exits 1 when nothing listens; only "could not run" is a failure (warnings don't parse as rows).
		start, budget := time.Now(), aiBudget(ctx, 20*time.Second)
		out, err := collectors.Combined(budget, "lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "+c", "0")
		if err == nil && time.Since(start) >= budget {
			err = errors.New("lsof timed out") // killed on timeout: the list would be partial
		}
		if err != nil {
			return nil, fmt.Errorf("listen list: %w", err)
		}
		return collectors.ParseLsofListen(out), nil
	}
	for _, args := range [][]string{{"ss", "-ltnpH"}, {"ss", "-ltnp"}, {"netstat", "-ltnp"}} {
		if out, err := collectors.Exec(aiBudget(ctx, 15*time.Second), nil, args[0], args[1:]...); err == nil {
			return collectors.ParseSSListen(out), nil
		}
	}
	return nil, errors.New("listen list: ss and netstat failed")
}

// ─── installs ────────────────────────────────────────────────────────────────

// HKLM (64 + 32 bit), every loaded user hive (HKEY_USERS\S-1-5-21-*, user = its profile folder) and
// Appx for all users. "done" proves the script ran to the end.
const aiWinInstallsPS = `$ErrorActionPreference='SilentlyContinue'
$s=[char]31
$u='Software\Microsoft\Windows\CurrentVersion\Uninstall\*'
$w='Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
foreach ($k in @("HKLM:\$u","HKLM:\$w")) {
  Get-ItemProperty $k | Where-Object { $_.DisplayName } | ForEach-Object { "reg$s$($_.DisplayName)$s$($_.DisplayVersion)$s$($_.Publisher)$s" }
}
foreach ($h in @(Get-ChildItem Registry::HKEY_USERS | Where-Object { $_.PSChildName -match '^S-1-5-21-[\d-]+$' })) {
  $sid=$h.PSChildName; $n=''
  $pp=(Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid").ProfileImagePath
  if ($pp) { $n=Split-Path $pp -Leaf }
  foreach ($k in @("Registry::HKEY_USERS\$sid\$u","Registry::HKEY_USERS\$sid\$w")) {
    Get-ItemProperty $k | Where-Object { $_.DisplayName } | ForEach-Object { "reg$s$($_.DisplayName)$s$($_.DisplayVersion)$s$($_.Publisher)$s$n" }
  }
}
Get-AppxPackage -AllUsers | Where-Object { -not $_.IsFramework } | ForEach-Object {
  $us=@($_.PackageUserInformation | ForEach-Object { $_.UserSecurityId.Username }) -join ','
  "appx$s$($_.Name)$s$($_.Version)$s$($_.Publisher)$s$us"
}
'done'`

func aiInstalls(ctx context.Context, goos string, homes []aiHome, idx *aiIndex) ([]collectors.AIInstall, error) {
	switch goos {
	case "windows":
		out, err := collectors.PowerShell(aiBudget(ctx, 45*time.Second), nil, aiWinInstallsPS)
		if err != nil || !strings.HasSuffix(strings.TrimSpace(out), "done") {
			return nil, fmt.Errorf("install list incomplete: %v", err)
		}
		return collectors.ParseWinInstalls(out), nil
	case "darwin":
		return aiMacApps(ctx, homes, idx), nil
	}
	return nil, nil // Linux: dpkg / rpm names come from software()
}

// aiMacApps lists /Applications and ~/Applications bundles; the version is read only for catalogue matches.
func aiMacApps(ctx context.Context, homes []aiHome, idx *aiIndex) []collectors.AIInstall {
	dirs := []aiPath{{Path: "/Applications"}}
	for _, h := range homes {
		dirs = append(dirs, aiPath{Path: filepath.Join(h.Dir, "Applications"), User: h.User})
	}
	var out []collectors.AIInstall
	for _, d := range dirs {
		ents, _ := os.ReadDir(d.Path)
		for _, e := range ents {
			name := strings.TrimSuffix(e.Name(), ".app")
			if name == e.Name() || idx.match.Match(name, "") == "" || ctx.Err() != nil {
				continue
			}
			in := collectors.AIInstall{Source: "app", Name: name}
			if d.User != "" {
				in.Users = []string{d.User}
			}
			v, _ := collectors.Exec(aiBudget(ctx, 5*time.Second), nil, "defaults", "read",
				filepath.Join(d.Path, e.Name(), "Contents", "Info"), "CFBundleShortVersionString")
			in.Version = collectors.ParsePlistVersion(v)
			out = append(out, in)
		}
	}
	return out
}

// ─── GPU ─────────────────────────────────────────────────────────────────────

func aiGPUs(ctx context.Context, goos string) ([]collectors.AIGPU, error) {
	if goos == "darwin" {
		return nil, nil
	}
	bin := collectors.Which("nvidia-smi",
		filepath.Join(os.Getenv("SystemRoot"), "System32", "nvidia-smi.exe"),
		filepath.Join(os.Getenv("ProgramFiles"), "NVIDIA Corporation", "NVSMI", "nvidia-smi.exe"))
	if bin == "" {
		return nil, nil
	}
	start := time.Now()
	budget := aiBudget(ctx, 10*time.Second)
	g, err := collectors.Exec(budget, nil, bin, "--query-gpu=uuid,name,memory.total", "--format=csv,noheader,nounits")
	if err != nil {
		return nil, err
	}
	apps, _ := collectors.Exec(aiBudget(ctx, budget-time.Since(start)), nil, bin,
		"--query-compute-apps=gpu_uuid,process_name", "--format=csv,noheader")
	return collectors.ParseNvidia(g, apps), nil
}

// ─── files: install paths, MCP configs, Python packages, model files ─────────

func aiFiles(ctx context.Context, idx *aiIndex, homes []aiHome) []aiFound {
	var out []aiFound
	for _, o := range idx.installPaths {
		if _, err := os.Stat(o.Path); err == nil {
			out = append(out, aiFound{key: o.key, user: o.User})
		}
	}
	for _, o := range idx.mcpFiles {
		st, err := os.Stat(o.Path)
		if err != nil || st.IsDir() || st.Size() > aiMaxMCPFile {
			continue
		}
		b, err := os.ReadFile(o.Path)
		if err != nil {
			continue
		}
		servers, _ := collectors.ParseMCPConfig(b)
		// A product's own config file is evidence of the product; a shared one (VS Code) only with servers in it.
		if len(servers) > 0 || !aiGenericCategory(idx.byKey[o.key].Category) {
			out = append(out, aiFound{key: o.key, user: o.User, mcp: servers})
		}
	}
	for _, sp := range aiSitePackages(idx.goos, homes) {
		out = append(out, aiReadSitePkgs(idx, sp)...)
	}
	for _, r := range idx.modelRoots {
		if ctx.Err() != nil {
			break
		}
		if ms := aiWalkModels(ctx, r.Path, r.exts, collectors.RootLabel(r.Path, r.Home)); len(ms) > 0 {
			out = append(out, aiFound{key: r.key, user: r.User, models: ms})
		}
	}
	return out
}

// aiReadSitePkgs: the AI packages in one site-packages folder, from its dist-info / egg-info folder names.
func aiReadSitePkgs(idx *aiIndex, sp aiPath) []aiFound {
	var out []aiFound
	ents, _ := os.ReadDir(sp.Path)
	for _, e := range ents {
		name, ver, ok := collectors.ParseDistInfo(e.Name())
		if !ok || !e.IsDir() {
			continue
		}
		for _, k := range idx.pip[name] {
			out = append(out, aiFound{key: k, user: sp.User, version: ver})
		}
	}
	return out
}

// aiVenvSitePackages: site-packages of the virtual environments whose Python is running now. Developer
// machines keep AI SDKs in project venvs, not the system Python. The venv is found from the interpreter
// path (<venv>\Scripts\python.exe, <venv>/bin/python) and confirmed by its pyvenv.cfg; nothing is run.
func aiVenvSitePackages(goos string, procs []collectors.AIProc) []aiPath {
	var out []aiPath
	seen := map[string]bool{}
	for _, p := range procs {
		exe := p.Path
		if goos == "linux" {
			exe = aiArgv0(p.PID, exe) // /proc/<pid>/exe resolves a venv's python link to the system binary
		}
		if exe == "" || !strings.HasPrefix(strings.ToLower(filepath.Base(exe)), "python") {
			continue
		}
		root := filepath.Dir(filepath.Dir(exe))
		if k := aiNormPath(root); seen[k] || len(out) >= aiMaxSitePkgs {
			continue
		} else {
			seen[k] = true
		}
		if _, err := os.Stat(filepath.Join(root, "pyvenv.cfg")); err != nil {
			continue
		}
		pattern := filepath.Join(root, "lib", "python3*", "site-packages")
		if goos == "windows" {
			pattern = filepath.Join(root, "Lib", "site-packages")
		}
		matches, _ := filepath.Glob(pattern)
		for _, m := range matches {
			out = append(out, aiPath{Path: m, User: p.User})
		}
	}
	return out
}

// aiArgv0: the absolute program path a Linux process was started as (first cmdline field only), else fallback.
func aiArgv0(pid int, fallback string) string {
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/cmdline")
	if err != nil {
		return fallback
	}
	if a, _, _ := strings.Cut(string(b), "\x00"); filepath.IsAbs(a) {
		return a
	}
	return fallback
}

// aiSitePackages: system and per-user site-packages folders. Only their folder NAMES are read; running a
// user-writable interpreter as root / SYSTEM would let any user run code as the agent.
func aiSitePackages(goos string, homes []aiHome) []aiPath {
	var machine, perHome []string
	switch goos {
	case "windows":
		pf := os.Getenv("ProgramFiles")
		if pf == "" {
			pf = `C:\Program Files`
		}
		pd := os.Getenv("ProgramData")
		if pd == "" {
			pd = `C:\ProgramData`
		}
		machine = []string{pf + `\Python3*\Lib\site-packages`, `C:\Python3*\Lib\site-packages`,
			pd + `\miniconda3\Lib\site-packages`, pd + `\anaconda3\Lib\site-packages`}
		perHome = []string{`AppData\Local\Programs\Python\Python3*\Lib\site-packages`, `AppData\Roaming\Python\Python3*\site-packages`,
			`miniconda3\Lib\site-packages`, `anaconda3\Lib\site-packages`}
	case "darwin":
		machine = []string{"/Library/Frameworks/Python.framework/Versions/*/lib/python3*/site-packages",
			"/opt/homebrew/lib/python3*/site-packages", "/usr/local/lib/python3*/site-packages"}
		perHome = []string{"Library/Python/3*/lib/python/site-packages", "miniconda3/lib/python3*/site-packages",
			"anaconda3/lib/python3*/site-packages"}
	default:
		machine = []string{"/usr/lib/python3*/site-packages", "/usr/lib/python3*/dist-packages",
			"/usr/lib64/python3*/site-packages", "/usr/local/lib/python3*/site-packages",
			"/usr/local/lib/python3*/dist-packages", "/opt/conda/lib/python3*/site-packages"}
		perHome = []string{".local/lib/python3*/site-packages", "miniconda3/lib/python3*/site-packages",
			"anaconda3/lib/python3*/site-packages"}
	}
	var out []aiPath
	seen := map[string]bool{}
	add := func(pattern, usr string) {
		matches, _ := filepath.Glob(pattern)
		for _, m := range matches {
			if k := aiNormPath(m); !seen[k] && len(out) < aiMaxSitePkgs {
				seen[k] = true
				out = append(out, aiPath{Path: m, User: usr})
			}
		}
	}
	for _, p := range machine {
		add(p, "")
	}
	for _, h := range homes {
		for _, p := range perHome {
			add(filepath.Join(h.Dir, p), h.User)
		}
	}
	return out
}

// aiWalkModels lists model files under one catalogue root: names + sizes, never contents. An Ollama
// store (a "manifests" folder) is listed by its manifest paths, since its blobs have no names.
func aiWalkModels(ctx context.Context, root string, exts []string, label string) []collectors.AIModel {
	root, err := filepath.EvalSymlinks(root) // a model store moved to another disk is often a link
	if err != nil {
		return nil
	}
	ollama := false
	if st, err := os.Stat(filepath.Join(root, "manifests")); err == nil && st.IsDir() {
		root, ollama = filepath.Join(root, "manifests"), true
	}
	deadline := time.Now().Add(aiWalkBudget)
	stop := errors.New("stop")
	visited := 0
	var out []collectors.AIModel
	_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			if d != nil && d.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		visited++
		if len(out) >= aiMaxModelFiles || visited > aiMaxWalkEntries || time.Now().After(deadline) || ctx.Err() != nil {
			return stop
		}
		rel, rerr := filepath.Rel(root, p)
		if rerr != nil || rel == "." {
			return nil
		}
		rel = filepath.ToSlash(rel)
		if d.IsDir() {
			if strings.Count(rel, "/")+1 >= aiMaxDepth {
				return fs.SkipDir
			}
			return nil
		}
		if ollama {
			if n := collectors.OllamaManifestName(rel); n != "" {
				out = append(out, collectors.AIModel{Name: n, RootLabel: label})
			}
			return nil
		}
		if !aiHasExt(d.Name(), exts) {
			return nil
		}
		m := collectors.AIModel{Name: collectors.HFModelName(rel), RootLabel: label}
		if st, err := os.Stat(p); err == nil && st.Mode().IsRegular() { // follows a hub snapshot link, for the size only
			sz := st.Size()
			m.SizeBytes = &sz
		}
		out = append(out, m)
		return nil
	})
	return out
}

func aiHasExt(name string, exts []string) bool {
	n := strings.ToLower(name)
	for _, e := range exts {
		if e != "" && strings.HasSuffix(n, strings.ToLower(e)) {
			return true
		}
	}
	return false
}

// ─── attribution ─────────────────────────────────────────────────────────────

type aiAcc struct {
	key      string
	version  string
	vprio    int
	pids     map[int]bool
	apiPorts map[int]bool
	users    map[string]string // lower -> as seen
	listen   []collectors.AIListen
	models   []collectors.AIModel
	mcp      []collectors.AIMCPServer
}

type aiAccs map[string]*aiAcc

func (a aiAccs) get(key string) *aiAcc {
	if a[key] == nil {
		a[key] = &aiAcc{key: key, pids: map[int]bool{}, apiPorts: map[int]bool{}, users: map[string]string{}}
	}
	return a[key]
}

func (x *aiAcc) addUser(u string) {
	if u = collectors.CleanUser(u); u != "" {
		if _, ok := x.users[strings.ToLower(u)]; !ok {
			x.users[strings.ToLower(u)] = u
		}
	}
}

// setVersion keeps the most trusted version: 2 = the running API, 1 = install / package record.
func (x *aiAcc) setVersion(v string, prio int) {
	if v = strings.TrimSpace(v); v != "" && prio > x.vprio {
		x.version, x.vprio = v, prio
	}
}

func (x *aiAcc) addModels(ms []collectors.AIModel) {
	for _, m := range ms {
		dup := false
		for i := range x.models {
			if x.models[i].Name == m.Name {
				dup = true
				if x.models[i].SizeBytes == nil {
					x.models[i].SizeBytes = m.SizeBytes
				}
				break
			}
		}
		if !dup && len(x.models) < aiMaxModels {
			x.models = append(x.models, m)
		}
	}
}

func (x *aiAcc) addMCP(ss []collectors.AIMCPServer) {
	for _, s := range ss {
		dup := false
		for _, have := range x.mcp {
			dup = dup || have == s
		}
		if !dup {
			x.mcp = append(x.mcp, s)
		}
	}
}

// aiAttribute turns everything seen into per-key accumulators. Listen sockets alone never create an
// item (ports like 3000 / 5000 / 8080 are shared with unrelated software).
func aiAttribute(idx *aiIndex, raw *aiRaw, pkgs []sw) aiAccs {
	accs := aiAccs{}
	for _, p := range pkgs {
		if k := idx.match.Match(p.Name, ""); k != "" {
			accs.get(k).setVersion(p.Version, 1)
		}
	}
	for _, in := range raw.installs {
		if k := idx.match.MatchInstall(in); k != "" {
			a := accs.get(k)
			a.setVersion(in.Version, 1)
			for _, u := range in.Users {
				a.addUser(u)
			}
		}
	}
	for _, f := range raw.found {
		a := accs.get(f.key)
		a.addUser(f.user)
		a.setVersion(f.version, 1)
		a.addModels(f.models)
		a.addMCP(f.mcp)
	}
	for _, p := range raw.procs {
		for _, k := range idx.procKeys(p) {
			a := accs.get(k)
			a.pids[p.PID] = true
			a.addUser(p.User)
		}
	}
	return accs
}

// aiAPI: a loopback model listing. An OpenAI-shaped reply is not product-specific, so it only enriches
// a product already seen; Ollama's /api/tags shape is its own and is proof by itself.
type aiAPI struct {
	key, path, versionPath string
	needSeen               bool
	parse                  func([]byte) ([]collectors.AIModel, bool)
}

var aiAPIs = []aiAPI{
	{key: "ollama", path: "/api/tags", versionPath: "/api/version", parse: collectors.ParseOllamaTags},
	{key: "lmstudio", path: "/v1/models", needSeen: true, parse: collectors.ParseOpenAIModels},
}

func aiProbeAPIs(ctx context.Context, idx *aiIndex, accs aiAccs, listens []collectors.AIListen) {
	for _, api := range aiAPIs {
		e := idx.byKey[api.key]
		if e == nil || (api.needSeen && accs[api.key] == nil) {
			continue
		}
		for _, port := range aiAPIPorts(e.Ports, accs[api.key], listens) {
			body, ok := aiLocalGet(ctx, port, api.path)
			if !ok {
				continue
			}
			ms, ok := api.parse(body)
			if !ok {
				continue
			}
			a := accs.get(api.key)
			a.apiPorts[port] = true
			a.addModels(ms)
			if api.versionPath != "" && a.vprio < 2 {
				if vb, ok := aiLocalGet(ctx, port, api.versionPath); ok {
					a.setVersion(collectors.ParseOllamaVersion(vb), 2)
				}
			}
		}
	}
}

// aiAPIPorts: the product's default ports, then the ports its own processes listen on (capped).
func aiAPIPorts(defaults []int, a *aiAcc, listens []collectors.AIListen) []int {
	var out []int
	add := func(p int) {
		for _, have := range out {
			if have == p {
				return
			}
		}
		if p > 0 && len(out) < aiMaxAPIPorts {
			out = append(out, p)
		}
	}
	for _, p := range defaults {
		add(p)
	}
	if a != nil {
		for _, l := range listens {
			if a.pids[l.PID] {
				add(l.Port)
			}
		}
	}
	return out
}

var aiLoopback = &http.Client{
	Timeout:       aiHTTPTimeout,
	Transport:     &http.Transport{Proxy: nil, DisableKeepAlives: true},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

// aiLocalGet: GET http://127.0.0.1:port/path, 3 s, 1 MiB, no proxy, no redirects. Loopback only.
func aiLocalGet(ctx context.Context, port int, path string) ([]byte, bool) {
	req, err := http.NewRequestWithContext(ctx, "GET", "http://127.0.0.1:"+strconv.Itoa(port)+path, nil)
	if err != nil {
		return nil, false
	}
	resp, err := aiLoopback.Do(req)
	if err != nil {
		return nil, false
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, false
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	return b, err == nil
}

// aiAttachListens gives each item the sockets of its own processes, plus every socket on a port its
// API answered on (a container proxy owns the socket then, not the product's process).
func aiAttachListens(accs aiAccs, listens []collectors.AIListen) {
	for _, a := range accs {
		for _, l := range listens {
			if (l.PID > 0 && a.pids[l.PID]) || a.apiPorts[l.Port] {
				dup := false
				for _, have := range a.listen {
					dup = dup || (have.Port == l.Port && have.Bind == l.Bind)
				}
				if !dup && len(a.listen) < aiMaxListen {
					a.listen = append(a.listen, l)
				}
			}
		}
	}
}

// ─── payload (server allow-list: service.clean_item / _clean_gpu) ────────────

type aiItem struct {
	Key        string                   `json:"key"`
	Name       string                   `json:"name"`
	Version    string                   `json:"version,omitempty"`
	Running    *bool                    `json:"running"` // null = cannot tell on this host
	Users      []string                 `json:"users"`
	Listen     []collectors.AIListen    `json:"listen"`
	Models     []collectors.AIModel     `json:"models"`
	MCPServers []collectors.AIMCPServer `json:"mcp_servers"`
}

func aiPayload(idx *aiIndex, accs aiAccs, gpus []collectors.AIGPU) map[string]any {
	items := []aiItem{}
	for _, a := range accs {
		e := idx.byKey[a.key]
		if e == nil {
			continue
		}
		it := aiItem{Key: a.key, Name: e.Name, Version: a.version, Users: []string{},
			Listen: append([]collectors.AIListen{}, a.listen...), Models: append([]collectors.AIModel{}, a.models...),
			MCPServers: append([]collectors.AIMCPServer{}, a.mcp...)}
		running := len(a.pids) > 0 || len(a.apiPorts) > 0
		if running || idx.detectable(a.key) {
			it.Running = &running
		}
		for _, u := range a.users {
			it.Users = append(it.Users, u)
		}
		sort.Slice(it.Users, func(i, j int) bool { return strings.ToLower(it.Users[i]) < strings.ToLower(it.Users[j]) })
		sort.Slice(it.Listen, func(i, j int) bool {
			if it.Listen[i].Port != it.Listen[j].Port {
				return it.Listen[i].Port < it.Listen[j].Port
			}
			return it.Listen[i].Bind < it.Listen[j].Bind
		})
		sort.Slice(it.Models, func(i, j int) bool { return it.Models[i].Name < it.Models[j].Name })
		items = append(items, it)
	}
	sort.Slice(items, func(i, j int) bool { return items[i].Key < items[j].Key })
	if gpus == nil {
		gpus = []collectors.AIGPU{}
	}
	return map[string]any{"ai_items": items, "gpu": gpus}
}

// ─── small helpers ───────────────────────────────────────────────────────────

func aiHasStr(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}

func aiUniq(a, b string) []string {
	if b == "" || b == a {
		return []string{a}
	}
	return []string{a, b}
}
