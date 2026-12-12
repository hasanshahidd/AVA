package main

import (
	"reflect"
	"testing"
	"time"
)

var netTestServices = map[string][]string{
	"openai":       {"chatgpt.com", "openai.com", "oaiusercontent.com"},
	"anthropic":    {"claude.ai", "anthropic.com"},
	"azure-openai": {"openai.azure.com"},
}

func TestNetService(t *testing.T) {
	for name, want := range map[string]string{
		"chatgpt.com": "openai", "API.OpenAI.com.": "openai", "files.oaiusercontent.com": "openai",
		"claude.ai": "anthropic", "notclaude.ai": "", "openai.com.evil.example": "", "": "",
		"myres.openai.azure.com": "azure-openai",
	} {
		if got := netService(name, netTestServices); got != want {
			t.Errorf("netService(%q) = %q, want %q", name, got, want)
		}
	}
}

const netstatSample = `
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1452
  TCP    10.0.0.5:50422         104.18.32.47:443       ESTABLISHED     6120
  TCP    10.0.0.5:50430         160.79.104.10:443      HERGESTELLT     7001
  TCP    10.0.0.5:50431         160.79.104.10:443      TIME_WAIT       0
  TCP    127.0.0.1:5939         127.0.0.1:50000        ESTABLISHED     88
  TCP    [::]:135               [::]:0                 LISTENING       1452
  TCP    [2001:db8::5]:50500    [2606:4700::6810:84e5]:443  ESTABLISHED  6120
  UDP    0.0.0.0:5353           *:*                                    2000
`

func TestNetParseNetstat(t *testing.T) {
	got := netParseNetstat(netstatSample)
	want := []netConn{{IP: "104.18.32.47", PID: 6120}, {IP: "160.79.104.10", PID: 7001}, {IP: "2606:4700::6810:84e5", PID: 6120}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("netstat: got %+v", got)
	}
}

const ipconfigSample = "\r\nWindows IP Configuration\r\n\r\n" +
	"    chatgpt.com\r\n    ----------------------------------------\r\n" +
	"    Record Name . . . . . : chatgpt.com\r\n    Record Type . . . . . : 1\r\n    Time To Live  . . . . : 46\r\n" +
	"    Data Length . . . . . : 4\r\n    Section . . . . . . . : Answer\r\n    A (Host) Record . . . : 104.18.32.47\r\n\r\n" +
	"    Record Name . . . . . : chatgpt.com\r\n    A (Host) Record . . . : 104.18.33.47\r\n\r\n\r\n" +
	"    api.anthropic.com\r\n    ----------------------------------------\r\n" +
	"    Eintragsname . . . . : api.anthropic.com\r\n    CNAME-Eintrag  . . . : api.anthropic.com.cdn.cloudflare.net\r\n\r\n" +
	"    Eintragsname . . . . : api.anthropic.com.cdn.cloudflare.net\r\n    AAAA-Eintrag . . . . : 2607:6bc0::10\r\n\r\n" +
	"    shared.example\r\n    ----------------------------------------\r\n" +
	"    Record Name . . . . . : shared.example\r\n    A (Host) Record . . . : 104.18.33.47\r\n\r\n" +
	"    nothing.example\r\n    ----------------------------------------\r\n    Name does not exist.\r\n"

func TestNetParseIPConfigAndClassify(t *testing.T) {
	blocks := netParseIPConfig(ipconfigSample)
	if len(blocks) != 4 || blocks[0].Names[0] != "chatgpt.com" || len(blocks[0].IPs) != 2 || blocks[1].IPs[0] != "2607:6bc0::10" {
		t.Fatalf("blocks: %+v", blocks)
	}
	got := netFromDNS(blocks, netTestServices)
	want := map[string]netAddr{
		"104.18.32.47":  {Service: "openai", Match: "dns"},
		"104.18.33.47":  {Service: "openai", Match: "ip"}, // also cached for another site: a shared CDN address
		"2607:6bc0::10": {Service: "anthropic", Match: "dns"},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("classify: %+v", got)
	}
	// one address cached for two AI services is ambiguous: left out
	clash := netFromDNS([]netDNSBlock{{Names: []string{"claude.ai"}, IPs: []string{"1.2.3.4"}},
		{Names: []string{"chatgpt.com"}, IPs: []string{"1.2.3.4"}}}, netTestServices)
	if len(clash) != 0 {
		t.Fatalf("clash: %+v", clash)
	}
	res := netFromResolve(map[string][]string{"chatgpt.com": {"104.18.32.47"}, "example.org": {"9.9.9.9"}}, netTestServices)
	if !reflect.DeepEqual(res, map[string]netAddr{"104.18.32.47": {Service: "openai", Match: "ip"}}) {
		t.Fatalf("resolve: %+v", res)
	}
}

const ssSample = `Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
0      0      10.0.0.7:41234      104.18.32.47:443  users:(("chrome",pid=2211,fd=31),("chrome",pid=2212,fd=9))
0      0      10.0.0.7:41236      [::ffff:160.79.104.10]:443 users:(("node",pid=900,fd=22))
0      0      127.0.0.1:5432      127.0.0.1:41000   users:(("postgres",pid=12,fd=5))
0      0      10.0.0.7:22         10.0.0.9:51000
`

const ssStateSample = `ESTAB 0 0 10.0.0.7:41234 104.18.32.47:443 users:(("firefox",pid=77,fd=3))`

func TestNetParseSS(t *testing.T) {
	got := netParseSS(ssSample)
	want := []netConn{{IP: "104.18.32.47", PID: 2211, Proc: "chrome"}, {IP: "160.79.104.10", PID: 900, Proc: "node"}, {IP: "10.0.0.9"}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("ss: got %+v", got)
	}
	if got := netParseSS(ssStateSample); !reflect.DeepEqual(got, []netConn{{IP: "104.18.32.47", PID: 77, Proc: "firefox"}}) {
		t.Fatalf("ss with state column: %+v", got)
	}
}

const lsofSample = `COMMAND            PID  USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME
ChatGPT            501  alice  23u  IPv4 0x1234567890abcdef      0t0  TCP 10.0.0.8:50111->104.18.32.47:443 (ESTABLISHED)
Google\x20Chrome\x20He 640  alice  30u  IPv6 0x2234567890abcdef      0t0  TCP [2001:db8::8]:50112->[2607:6bc0::10]:443 (ESTABLISHED)
rapportd           300  alice  5u   IPv4 0x3234567890abcdef      0t0  TCP 127.0.0.1:49152->127.0.0.1:49153 (ESTABLISHED)
`

func TestNetParseLsof(t *testing.T) {
	got := netParseLsof(lsofSample)
	want := []netConn{{IP: "104.18.32.47", PID: 501, Proc: "ChatGPT", User: "alice"},
		{IP: "2607:6bc0::10", PID: 640, Proc: "Google Chrome He", User: "alice"}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("lsof: got %+v", got)
	}
}

func TestNetRecordAggregates(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	w := &netWatch{addrs: map[string]netAddr{}, procs: map[int]netProcInfo{}, rows: map[netKey]*netRow{}}
	w.learn(map[string]netAddr{"104.18.32.47": {Service: "openai", Match: "ip"}, "160.79.104.10": {Service: "anthropic", Match: "dns"}}, now)
	// a resolved address never replaces a fresh DNS-cache one
	w.learn(map[string]netAddr{"160.79.104.10": {Service: "anthropic", Match: "ip"}}, now)
	if w.addrs["160.79.104.10"].Match != "dns" {
		t.Fatalf("dns match overwritten: %+v", w.addrs)
	}
	w.procs[10] = netProcInfo{Name: "chrome", User: "alice", Path: `C:\chrome.exe`, at: now}
	conns := []netConn{{IP: "104.18.32.47", PID: 10}, {IP: "104.18.32.47", PID: 10}, {IP: "160.79.104.10", PID: 10},
		{IP: "160.79.104.10", PID: 20, Proc: "claude", User: "bob"}}
	w.record(100, conns)
	w.record(101, conns[:1])
	rows := w.pushRows()
	want := []netPushRow{
		{User: "alice", Process: "chrome", Path: `C:\chrome.exe`, Service: "anthropic", Match: "dns", Samples: [][2]int64{{100, 1}}},
		{User: "bob", Process: "claude", Service: "anthropic", Match: "dns", Samples: [][2]int64{{100, 1}}},
		{User: "alice", Process: "chrome", Path: `C:\chrome.exe`, Service: "openai", Match: "ip", Samples: [][2]int64{{100, 2}, {101, 1}}},
	}
	if !reflect.DeepEqual(rows, want) {
		t.Fatalf("rows:\n got %+v\nwant %+v", rows, want)
	}
	// samples are capped per row while the server cannot take them
	for m := int64(0); m < netMaxSamples+10; m++ {
		w.record(200+m, conns[:1])
	}
	if n := len(w.rows[netKey{User: "alice", Proc: "chrome", Service: "openai"}].samples); n != netMaxSamples {
		t.Fatalf("cap: %d samples", n)
	}
}
