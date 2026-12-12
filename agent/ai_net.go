package main

// AI network watch (agent 1.4.1): which user and program talked to which AI service (ChatGPT, Claude, Copilot,
// Gemini, ...), when and how often. For the AI apps that keep no history on the PC (web chats, desktop chat apps).
//
// Once a minute the agent reads the PC's own tables: its open TCP connections with the owning process (netstat on
// Windows, ss on Linux, lsof on macOS) and, on Windows, the DNS cache (the names the PC looked up and their
// addresses). No packet capture, no driver, no TLS interception, never any content. The AI service list comes
// from the server (the "net" block of the AI catalogue); the minutes are pushed every 5 minutes to /api/agents/ai-net.
//
// An address is matched "dns" when the PC's DNS cache names it as that AI service and nothing else; "ip" when it is
// known only from resolving the AI names here (CDN addresses can be shared with other sites) or the cache also names
// another site for it. Our own lookups go straight to the DNS servers (Windows), so they never fill the cache we read.

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"avaagent/collectors"
)

const (
	netEvery        = time.Minute
	netPushEvery    = 5 * time.Minute
	netCmdBudget    = 20 * time.Second // one listing command
	netResolveEvery = 15 * time.Minute
	netResolveTotal = 20 * time.Second
	netAddrKeep     = 6 * time.Hour // a learned address stays matched this long (long-lived connections outlive the cache)
	netProcKeep     = 30 * time.Minute
	netMaxRows      = 2000
	netMaxSamples   = 1440 // per row while the server cannot take them (a day); the oldest go first
)

type netSpec struct {
	Services map[string][]string `json:"services"` // service key -> domain suffixes
	Resolve  []string            `json:"resolve"`  // names resolved here to learn the services' addresses
}

type netConn struct {
	IP   string
	PID  int
	Proc string // when the listing names it (ss, lsof)
	User string // lsof
}

type netDNSBlock struct {
	Names []string
	IPs   []string
}

type netAddr struct {
	Service string
	Match   string // dns | ip
	seen    time.Time
}

type netKey struct{ User, Proc, Service string }

type netRow struct {
	path    string
	match   string
	samples [][2]int64 // [unix minute, connections open at that minute]
}

type netProcInfo struct {
	Name, User, Path string
	at               time.Time
}

type netWatch struct {
	addrs    map[string]netAddr
	procs    map[int]netProcInfo
	rows     map[netKey]*netRow
	resolved time.Time
	pushed   time.Time
}

var (
	netRunning atomic.Bool
	netToken   atomic.Value // the latest api token (a re-enroll replaces it)
)

// netStart keeps the token current and starts the watch once; it samples in its own goroutine and never blocks the
// agent's other jobs.
func netStart(apiToken string) {
	netToken.Store(apiToken)
	if !netRunning.CompareAndSwap(false, true) {
		return
	}
	go func() {
		w := &netWatch{addrs: map[string]netAddr{}, procs: map[int]netProcInfo{}, rows: map[netKey]*netRow{}, pushed: time.Now()}
		for {
			w.tick(time.Now())
			time.Sleep(netEvery)
		}
	}()
}

func (w *netWatch) tick(now time.Time) {
	defer func() {
		if r := recover(); r != nil {
			fmt.Fprintln(os.Stderr, "AI network watch: panic:", r)
		}
	}()
	spec := netSpecFromCache()
	if spec == nil {
		return
	}
	if err := w.sample(spec, now); err != nil {
		fmt.Fprintln(os.Stderr, "AI network watch:", err)
	}
	if now.Sub(w.pushed) >= netPushEvery {
		w.pushed = now
		if err := w.push(); err != nil {
			fmt.Fprintln(os.Stderr, "AI network watch: push:", err)
		}
	}
}

// netSpecFromCache reads the "net" block of the cached AI catalogue (nil: AI discovery off or an older server).
func netSpecFromCache() *netSpec {
	b, err := os.ReadFile(aiCataloguePath())
	if err != nil {
		return nil
	}
	var c struct {
		Enabled *bool    `json:"enabled"`
		Net     *netSpec `json:"net"`
	}
	if json.Unmarshal(b, &c) != nil || (c.Enabled != nil && !*c.Enabled) || c.Net == nil || len(c.Net.Services) == 0 {
		return nil
	}
	return c.Net
}

// ─── one sample ──────────────────────────────────────────────────────────────

func (w *netWatch) sample(spec *netSpec, now time.Time) error {
	var conns []netConn
	dnsRead := false // a readable Windows DNS cache names the services already: no lookups of our own then
	switch runtime.GOOS {
	case "windows":
		out, err := collectors.Exec(netCmdBudget, nil, "netstat", "-ano")
		if err != nil {
			return fmt.Errorf("netstat: %w", err)
		}
		conns = netParseNetstat(out)
		// needs SYSTEM / admin on recent Windows builds (the agent's service account); empty otherwise
		if dns, derr := collectors.Exec(netCmdBudget, nil, "ipconfig", "/displaydns"); derr == nil {
			blocks := netParseIPConfig(dns)
			dnsRead = len(blocks) > 0
			w.learn(netFromDNS(blocks, spec.Services), now)
		}
	case "darwin":
		out, err := collectors.Combined(netCmdBudget, "lsof", "-nP", "-iTCP", "-sTCP:ESTABLISHED", "+c", "0")
		if err != nil {
			return fmt.Errorf("lsof: %w", err)
		}
		conns = netParseLsof(out)
	default:
		out, err := collectors.Exec(netCmdBudget, nil, "ss", "-tnpH", "state", "established")
		if err != nil {
			if out, err = collectors.Exec(netCmdBudget, nil, "ss", "-tnp", "state", "established"); err != nil {
				return fmt.Errorf("ss: %w", err)
			}
		}
		conns = netParseSS(out)
	}
	// shortcut: Linux/macOS still look the AI names up every 15 min (a customer's DNS-based AI alerts may see it)
	if !dnsRead && now.Sub(w.resolved) >= netResolveEvery {
		w.resolved = now
		w.learn(netFromResolve(netResolveAll(spec.Resolve), spec.Services), now)
	}
	for ip, a := range w.addrs {
		if now.Sub(a.seen) > netAddrKeep {
			delete(w.addrs, ip)
		}
	}
	var matched []netConn
	for _, c := range conns {
		if _, ok := w.addrs[c.IP]; ok {
			matched = append(matched, c)
		}
	}
	if len(matched) == 0 {
		return nil
	}
	w.describe(matched, now)
	w.record(now.Unix()/60, matched)
	return nil
}

// learn merges newly seen addresses: a DNS-cache match always wins; a resolved one never replaces a fresh DNS one.
func (w *netWatch) learn(found map[string]netAddr, now time.Time) {
	for ip, a := range found {
		if old, ok := w.addrs[ip]; ok && old.Match == "dns" && a.Match != "dns" && now.Sub(old.seen) < netAddrKeep {
			continue
		}
		a.seen = now
		w.addrs[ip] = a
	}
}

// describe fills name, user and path of each matched connection's process (cached per pid).
func (w *netWatch) describe(conns []netConn, now time.Time) {
	for pid, p := range w.procs {
		if now.Sub(p.at) > netProcKeep {
			delete(w.procs, pid)
		}
	}
	var missing []string
	for _, c := range conns {
		if _, ok := w.procs[c.PID]; ok || c.PID <= 0 {
			continue
		}
		switch runtime.GOOS {
		case "windows":
			missing = append(missing, strconv.Itoa(c.PID))
			w.procs[c.PID] = netProcInfo{at: now} // asked once per pid even when the lookup fails
		case "linux":
			dir := "/proc/" + strconv.Itoa(c.PID)
			exe, _ := os.Readlink(dir + "/exe")
			w.procs[c.PID] = netProcInfo{Name: c.Proc, User: aiProcUser(dir, map[string]string{}), Path: strings.TrimSuffix(exe, " (deleted)"), at: now}
		default:
			w.procs[c.PID] = netProcInfo{Name: c.Proc, User: c.User, at: now}
		}
	}
	if len(missing) == 0 {
		return
	}
	out, err := collectors.PowerShell(netCmdBudget, []string{"CAIVA_PIDS=" + strings.Join(missing, ",")}, netWinProcsPS)
	if err != nil {
		fmt.Fprintln(os.Stderr, "AI network watch: process names:", err)
	}
	for _, p := range collectors.ParseWinProcs(out) {
		w.procs[p.PID] = netProcInfo{Name: p.Name, User: p.User, Path: p.Path, at: now}
	}
}

// the processes behind AI connections only (a handful), so a PowerShell start is rare: once per new pid
const netWinProcsPS = `$ErrorActionPreference='SilentlyContinue'
$ids=@($env:CAIVA_PIDS -split ',' | ForEach-Object { [int]$_ })
$ps=@(); try { $ps=@(Get-Process -Id $ids -IncludeUserName) } catch { }
if ($ps.Count -eq 0) { $ps=@(Get-Process -Id $ids) }
foreach ($p in $ps) { "$($p.Id)|$($p.ProcessName)|$($p.UserName)|$($p.Path)" }`

// record adds one minute: per (user, program, service) the connections open now.
func (w *netWatch) record(minute int64, conns []netConn) {
	type acc struct {
		n    int64
		dns  bool
		path string
	}
	now := map[netKey]*acc{}
	for _, c := range conns {
		a := w.addrs[c.IP]
		p := w.procs[c.PID]
		name, user := p.Name, p.User
		if name == "" {
			name = c.Proc
		}
		if user == "" {
			user = c.User
		}
		k := netKey{User: user, Proc: name, Service: a.Service}
		x := now[k]
		if x == nil {
			x = &acc{}
			now[k] = x
		}
		x.n++
		x.dns = x.dns || a.Match == "dns"
		if p.Path != "" {
			x.path = p.Path
		}
	}
	for k, x := range now {
		r := w.rows[k]
		if r == nil {
			if len(w.rows) >= netMaxRows {
				continue
			}
			r = &netRow{match: "ip"}
			w.rows[k] = r
		}
		if x.dns {
			r.match = "dns"
		}
		if x.path != "" {
			r.path = x.path
		}
		r.samples = append(r.samples, [2]int64{minute, x.n})
		if len(r.samples) > netMaxSamples {
			r.samples = r.samples[len(r.samples)-netMaxSamples:]
		}
	}
}

type netPushRow struct {
	User    string     `json:"user"`
	Process string     `json:"process"`
	Path    string     `json:"path,omitempty"`
	Service string     `json:"service"`
	Match   string     `json:"match"`
	Samples [][2]int64 `json:"samples"`
}

func (w *netWatch) pushRows() []netPushRow {
	out := make([]netPushRow, 0, len(w.rows))
	for k, r := range w.rows {
		out = append(out, netPushRow{User: k.User, Process: k.Proc, Path: r.path, Service: k.Service, Match: r.match, Samples: r.samples})
	}
	sort.Slice(out, func(i, j int) bool {
		return out[i].Service+out[i].Process+out[i].User < out[j].Service+out[j].Process+out[j].User
	})
	return out
}

// push sends every pending minute; they are dropped only once the server stored them (it ignores minutes it has).
func (w *netWatch) push() error {
	if len(w.rows) == 0 {
		return nil
	}
	tok, _ := netToken.Load().(string)
	rb, code, err := post(base()+"/api/agents/ai-net", tok, map[string]any{"rows": w.pushRows()})
	if err != nil {
		return err
	}
	if code != 200 {
		return fmt.Errorf("refused (%d): %.200s", code, string(rb))
	}
	w.rows = map[netKey]*netRow{}
	return nil
}

// ─── matching names to services ──────────────────────────────────────────────

// netService: the AI service whose domain is name or a parent of it ("api.openai.com" -> openai), else "".
func netService(name string, services map[string][]string) string {
	n := strings.TrimSuffix(strings.ToLower(strings.TrimSpace(name)), ".")
	if n == "" {
		return ""
	}
	best, bestLen := "", 0
	for key, doms := range services {
		for _, d := range doms {
			d = strings.ToLower(d)
			if (n == d || strings.HasSuffix(n, "."+d)) && len(d) > bestLen { // the longest suffix wins
				best, bestLen = key, len(d)
			}
		}
	}
	return best
}

// netFromDNS: the addresses the DNS cache gives for AI names. An address also cached for a non-AI name (a shared
// CDN address) is only an "ip" match; one cached for two AI services is left out (ambiguous).
func netFromDNS(blocks []netDNSBlock, services map[string][]string) map[string]netAddr {
	ai, other, clash := map[string]string{}, map[string]bool{}, map[string]bool{}
	for _, b := range blocks {
		svc := ""
		for _, n := range b.Names {
			if svc = netService(n, services); svc != "" {
				break
			}
		}
		for _, ip := range b.IPs {
			switch {
			case svc == "":
				other[ip] = true
			case ai[ip] != "" && ai[ip] != svc:
				clash[ip] = true
			default:
				ai[ip] = svc
			}
		}
	}
	out := map[string]netAddr{}
	for ip, svc := range ai {
		if clash[ip] {
			continue
		}
		m := "dns"
		if other[ip] {
			m = "ip"
		}
		out[ip] = netAddr{Service: svc, Match: m}
	}
	return out
}

// netFromResolve: addresses learned by resolving the AI names here ("ip": the PC itself may have used others).
func netFromResolve(found map[string][]string, services map[string][]string) map[string]netAddr {
	blocks := make([]netDNSBlock, 0, len(found))
	for name, ips := range found {
		blocks = append(blocks, netDNSBlock{Names: []string{name}, IPs: ips})
	}
	out := netFromDNS(blocks, services)
	for ip, a := range out {
		a.Match = "ip"
		out[ip] = a
	}
	return out
}

// netResolveAll looks the names up (bounded in total). On Windows it asks the DNS servers directly, so the cache it
// reads stays the PC's own.
func netResolveAll(names []string) map[string][]string {
	r := net.DefaultResolver
	if runtime.GOOS == "windows" {
		r = &net.Resolver{PreferGo: true}
	}
	ctx, cancel := context.WithTimeout(context.Background(), netResolveTotal)
	defer cancel()
	out := map[string][]string{}
	for _, n := range names {
		if ctx.Err() != nil {
			break
		}
		one, c1 := context.WithTimeout(ctx, 3*time.Second)
		addrs, err := r.LookupIPAddr(one, n)
		c1()
		if err != nil {
			continue
		}
		for _, a := range addrs {
			out[n] = append(out[n], a.IP.String())
		}
	}
	return out
}

// ─── parsing the listings ────────────────────────────────────────────────────

// netRemote: the address of "host:port" when it is a real remote one (not loopback, not unspecified).
func netRemote(s string) (string, bool) {
	i := strings.LastIndex(s, ":")
	if i <= 0 {
		return "", false
	}
	ip := net.ParseIP(collectors.NormBind(s[:i]))
	if ip == nil || ip.IsLoopback() || ip.IsUnspecified() {
		return "", false
	}
	if v4 := ip.To4(); v4 != nil {
		return v4.String(), true
	}
	return ip.String(), true
}

// netParseNetstat reads Windows `netstat -ano` TCP rows (Proto Local Foreign State PID). The state word is in the
// system's language, so it is not read: a listening socket has no remote address and a closed one belongs to pid 0.
func netParseNetstat(out string) []netConn {
	var rows []netConn
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		if len(f) < 5 || !strings.HasPrefix(strings.ToUpper(f[0]), "TCP") {
			continue
		}
		ip, ok := netRemote(f[2])
		pid, err := strconv.Atoi(f[len(f)-1])
		if !ok || err != nil || pid <= 0 {
			continue
		}
		rows = append(rows, netConn{IP: ip, PID: pid})
	}
	return rows
}

// netParseIPConfig reads `ipconfig /displaydns`: blocks headed by the looked-up name over a line of dashes, then
// "label . . . : value" lines (labels are in the system's language, so only the values are read: names and addresses).
func netParseIPConfig(out string) []netDNSBlock {
	lines := strings.Split(strings.ReplaceAll(out, "\r", ""), "\n")
	var blocks []netDNSBlock
	var cur *netDNSBlock
	for i, line := range lines {
		t := strings.TrimSpace(line)
		if strings.HasPrefix(t, "---") && strings.Trim(t, "-") == "" {
			if i > 0 {
				blocks = append(blocks, netDNSBlock{Names: []string{strings.TrimSpace(lines[i-1])}})
				cur = &blocks[len(blocks)-1]
			}
			continue
		}
		if cur == nil {
			continue
		}
		_, v, ok := strings.Cut(t, ": ")
		if !ok {
			continue
		}
		v = strings.TrimSpace(v)
		if ip := net.ParseIP(v); ip != nil {
			cur.IPs = append(cur.IPs, ip.String())
		} else if strings.Contains(v, ".") && !strings.ContainsAny(v, " \t") {
			cur.Names = append(cur.Names, v) // the record's own name or a CNAME target
		}
	}
	return blocks
}

// netParseSS reads Linux `ss -tnp[H] state established`: the peer is the second host:port field; the process is in
// users:(("name",pid=N,fd=M)). The header line has no host:port fields.
func netParseSS(out string) []netConn {
	var rows []netConn
	for _, line := range strings.Split(out, "\n") {
		var addrs []string
		for _, f := range strings.Fields(line) {
			if i := strings.LastIndex(f, ":"); i > 0 && !strings.HasPrefix(f, "users:") {
				if _, err := strconv.Atoi(f[i+1:]); err == nil || f[i+1:] == "*" {
					addrs = append(addrs, f)
				}
			}
		}
		if len(addrs) < 2 {
			continue
		}
		ip, ok := netRemote(addrs[1])
		if !ok {
			continue
		}
		c := netConn{IP: ip}
		if i := strings.Index(line, "users:(("); i >= 0 {
			seg := line[i+8:]
			if a := strings.IndexByte(seg, '"'); a >= 0 {
				if b := strings.IndexByte(seg[a+1:], '"'); b >= 0 {
					c.Proc = seg[a+1 : a+1+b]
				}
			}
			if j := strings.Index(seg, "pid="); j >= 0 {
				n := seg[j+4:]
				k := strings.IndexFunc(n, func(r rune) bool { return r < '0' || r > '9' })
				if k < 0 {
					k = len(n)
				}
				c.PID, _ = strconv.Atoi(n[:k])
			}
		}
		rows = append(rows, c)
	}
	return rows
}

// netParseLsof reads macOS `lsof -nP -iTCP -sTCP:ESTABLISHED +c 0` (COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME).
func netParseLsof(out string) []netConn {
	var rows []netConn
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		if len(f) < 9 || f[0] == "COMMAND" {
			continue
		}
		name := f[len(f)-1]
		if strings.HasPrefix(name, "(") {
			name = f[len(f)-2]
		}
		_, peer, ok := strings.Cut(name, "->")
		if !ok {
			continue
		}
		ip, ok := netRemote(peer)
		pid, err := strconv.Atoi(f[1])
		if !ok || err != nil {
			continue
		}
		rows = append(rows, netConn{IP: ip, PID: pid, Proc: strings.ReplaceAll(f[0], `\x20`, " "), User: f[2]})
	}
	return rows
}
