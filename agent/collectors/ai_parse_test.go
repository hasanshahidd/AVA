package collectors

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

func TestNormBind(t *testing.T) {
	cases := map[string]string{
		"0.0.0.0": "0.0.0.0", "*": "0.0.0.0", "[::]": "::", "::": "::", "127.0.0.1": "127.0.0.1",
		"[::1]": "::1", "[::ffff:127.0.0.1]": "127.0.0.1", "127.0.0.53%lo": "127.0.0.53",
		"fe80::1%eth0": "fe80::1", "192.168.1.20": "192.168.1.20",
	}
	for in, want := range cases {
		if got := NormBind(in); got != want {
			t.Errorf("NormBind(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestParseSSListen(t *testing.T) {
	out := strings.Join([]string{
		"State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process", // ss without -H
		`LISTEN 0      4096       127.0.0.1:11434      0.0.0.0:*    users:(("ollama",pid=1234,fd=3))`,
		`LISTEN 0      4096         0.0.0.0:1234       0.0.0.0:*    users:(("lms",pid=77,fd=9),("lms",pid=78,fd=9))`,
		`LISTEN 0      511             [::]:7860          [::]:*    users:(("python3",pid=900,fd=5))`,
		`LISTEN 0      128                *:8188             *:*    users:(("python3",pid=901,fd=7))`,
		`LISTEN 0      4096   127.0.0.53%lo:53         0.0.0.0:*`,
		"tcp        0      0 0.0.0.0:22              0.0.0.0:*               LISTEN      612/sshd", // netstat -ltnp
		"tcp6       0      0 :::8000                 :::*                    LISTEN      -",
		"Proto Recv-Q Send-Q Local Address           Foreign Address         State       PID/Program name",
	}, "\n")
	want := []AIListen{
		{Port: 11434, Bind: "127.0.0.1", PID: 1234, Proc: "ollama"},
		{Port: 1234, Bind: "0.0.0.0", PID: 77, Proc: "lms"},
		{Port: 7860, Bind: "::", PID: 900, Proc: "python3"},
		{Port: 8188, Bind: "0.0.0.0", PID: 901, Proc: "python3"},
		{Port: 53, Bind: "127.0.0.53"},
		{Port: 22, Bind: "0.0.0.0", PID: 612, Proc: "sshd"},
		{Port: 8000, Bind: "::"},
	}
	if got := ParseSSListen(out); !reflect.DeepEqual(got, want) {
		t.Fatalf("ParseSSListen:\n got %+v\nwant %+v", got, want)
	}
}

func TestParseLsofListen(t *testing.T) {
	out := strings.Join([]string{
		"COMMAND     PID  USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME",
		"ollama     1234 alice    3u  IPv4 0x1234567890abcdef      0t0  TCP 127.0.0.1:11434 (LISTEN)",
		`LM\x20Studio 555 alice  40u  IPv6 0x2234567890abcdef      0t0  TCP *:1234 (LISTEN)`,
		"node        321 bob     22u  IPv6 0x3234567890abcdef      0t0  TCP [::1]:3000 (LISTEN)",
		"lsof: WARNING: can't stat() nfs file system /Volumes/x",
	}, "\n")
	want := []AIListen{
		{Port: 11434, Bind: "127.0.0.1", PID: 1234, Proc: "ollama"},
		{Port: 1234, Bind: "0.0.0.0", PID: 555, Proc: "LM Studio"},
		{Port: 3000, Bind: "::1", PID: 321, Proc: "node"},
	}
	if got := ParseLsofListen(out); !reflect.DeepEqual(got, want) {
		t.Fatalf("ParseLsofListen:\n got %+v\nwant %+v", got, want)
	}
}

func TestParseWinListen(t *testing.T) {
	out := "0.0.0.0|11434|4120\r\n::|11434|4120\r\n127.0.0.1|1234|880\r\n::1|1234|880\r\n0.0.0.0|11434|4120\r\njunk\r\n|5|1\r\n"
	want := []AIListen{
		{Port: 11434, Bind: "0.0.0.0", PID: 4120}, {Port: 11434, Bind: "::", PID: 4120},
		{Port: 1234, Bind: "127.0.0.1", PID: 880}, {Port: 1234, Bind: "::1", PID: 880},
	}
	if got := ParseWinListen(out); !reflect.DeepEqual(got, want) {
		t.Fatalf("ParseWinListen:\n got %+v\nwant %+v", got, want)
	}
}

func TestListenJSONHidesPIDAndProcess(t *testing.T) {
	b, _ := json.Marshal(AIListen{Port: 11434, Bind: "0.0.0.0", PID: 9, Proc: "ollama"})
	if string(b) != `{"port":11434,"bind":"0.0.0.0"}` {
		t.Fatalf("got %s", b)
	}
}

func TestParseProcs(t *testing.T) {
	win := "4120|ollama|NT AUTHORITY\\SYSTEM|C:\\Users\\alice\\AppData\\Local\\Programs\\Ollama\\ollama.exe\r\n" +
		"88|ollama app|DESKTOP-1\\alice|\r\n4|System||\r\nbad|x||\r\n"
	wantWin := []AIProc{
		{PID: 4120, Name: "ollama", User: "SYSTEM", Path: `C:\Users\alice\AppData\Local\Programs\Ollama\ollama.exe`},
		{PID: 88, Name: "ollama app", User: "alice"},
		{PID: 4, Name: "System"},
	}
	if got := ParseWinProcs(win); !reflect.DeepEqual(got, wantWin) {
		t.Fatalf("ParseWinProcs:\n got %+v\nwant %+v", got, wantWin)
	}
	mac := "  1 root /sbin/launchd\n 555 alice /Applications/LM Studio.app/Contents/MacOS/LM Studio\n 77 bob ollama\n"
	wantMac := []AIProc{
		{PID: 1, Name: "launchd", User: "root", Path: "/sbin/launchd"},
		{PID: 555, Name: "LM Studio", User: "alice", Path: "/Applications/LM Studio.app/Contents/MacOS/LM Studio"},
		{PID: 77, Name: "ollama", User: "bob"},
	}
	if got := ParsePsProcs(mac); !reflect.DeepEqual(got, wantMac) {
		t.Fatalf("ParsePsProcs:\n got %+v\nwant %+v", got, wantMac)
	}
	for in, want := range map[string]string{"Ollama.EXE": "ollama", `C:\x\LM Studio.exe`: "lm studio", "/usr/bin/ollama": "ollama", "": ""} {
		if got := ProcName(in); got != want {
			t.Errorf("ProcName(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestParseOllamaAndOpenAI(t *testing.T) {
	tags := `{"models":[{"name":"qwen2:0.5b","model":"qwen2:0.5b","size":352164041,"digest":"abc"},` +
		`{"model":"hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M","size":807694464},{"name":""}]}`
	ms, ok := ParseOllamaTags([]byte(tags))
	if !ok || len(ms) != 2 || ms[0].Name != "qwen2:0.5b" || *ms[0].SizeBytes != 352164041 ||
		ms[1].Name != "hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M" {
		t.Fatalf("ParseOllamaTags = %+v %v", ms, ok)
	}
	if ms, ok := ParseOllamaTags([]byte(`{"models":[]}`)); !ok || len(ms) != 0 {
		t.Fatal("an Ollama with no models still answered as Ollama")
	}
	for _, bad := range []string{`{"data":[]}`, `<html>`, ``, `{"models":null}`} {
		if _, ok := ParseOllamaTags([]byte(bad)); ok {
			t.Errorf("ParseOllamaTags(%q) must not be Ollama", bad)
		}
	}
	if v := ParseOllamaVersion([]byte(`{"version":"0.5.7"}`)); v != "0.5.7" {
		t.Fatalf("ParseOllamaVersion = %q", v)
	}
	lm := `{"data":[{"id":"qwen2-0.5b-instruct","object":"model","owned_by":"organization_owner"},{"id":"text-embedding-nomic-embed-text-v1.5","object":"model"}],"object":"list"}`
	ms, ok = ParseOpenAIModels([]byte(lm))
	if !ok || len(ms) != 2 || ms[0].Name != "qwen2-0.5b-instruct" || ms[0].SizeBytes != nil {
		t.Fatalf("ParseOpenAIModels = %+v %v", ms, ok)
	}
	if _, ok := ParseOpenAIModels([]byte(`{"models":[]}`)); ok {
		t.Fatal("Ollama's shape is not an OpenAI model list")
	}
}

func TestModelNamesAndRootLabel(t *testing.T) {
	manifests := []struct{ in, want string }{
		{"registry.ollama.ai/library/llama3/8b", "llama3:8b"},
		{"registry.ollama.ai/someone/mymodel/latest", "someone/mymodel:latest"},
		{"hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF/Q4_K_M", "hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M"},
		{"registry.ollama.ai/library/llama3", ""},
	}
	for _, c := range manifests {
		if got := OllamaManifestName(c.in); got != c.want {
			t.Errorf("OllamaManifestName(%q) = %q, want %q", c.in, got, c.want)
		}
	}
	files := []struct{ in, want string }{
		{"models--Qwen--Qwen2-0.5B/snapshots/abc123/model.safetensors", "Qwen/Qwen2-0.5B/model.safetensors"},
		{"publisher/repo/qwen2-0_5b-instruct-q4_k_m.gguf", "qwen2-0_5b-instruct-q4_k_m.gguf"},
		{"model.gguf", "model.gguf"},
	}
	for _, c := range files {
		if got := HFModelName(c.in); got != c.want {
			t.Errorf("HFModelName(%q) = %q, want %q", c.in, got, c.want)
		}
	}
	cases := []struct{ root, home, want string }{
		{"/home/alice/.ollama/models", "/home/alice", ".ollama/models"},
		{`C:\Users\alice\.lmstudio\models`, `C:\Users\alice`, ".lmstudio/models"},
		{`C:\Users\Alice\AppData\Local\nomic.ai\GPT4All`, `c:\users\alice`, "AppData/Local/nomic.ai/GPT4All"},
		{"/usr/share/ollama/.ollama/models", "", "usr/share/ollama/.ollama/models"},
		{`D:\models`, "", "models"},
	}
	for _, c := range cases {
		if got := RootLabel(c.root, c.home); got != c.want {
			t.Errorf("RootLabel(%q, %q) = %q, want %q", c.root, c.home, got, c.want)
		}
	}
}

func TestParseDistInfo(t *testing.T) {
	cases := []struct{ dir, name, ver string }{
		{"torch-2.1.0.dist-info", "torch", "2.1.0"},
		{"llama_cpp_python-0.2.20.dist-info", "llama-cpp-python", "0.2.20"},
		{"Sentence_Transformers-2.2.2.dist-info", "sentence-transformers", "2.2.2"},
		{"openai-1.3.0-py3.11.egg-info", "openai", "1.3.0"},
	}
	for _, c := range cases {
		n, v, ok := ParseDistInfo(c.dir)
		if !ok || n != c.name || v != c.ver {
			t.Errorf("ParseDistInfo(%q) = %q %q %v", c.dir, n, v, ok)
		}
	}
	for _, bad := range []string{"torch", "__pycache__", "-1.0.dist-info"} {
		if _, _, ok := ParseDistInfo(bad); ok {
			t.Errorf("ParseDistInfo(%q) must fail", bad)
		}
	}
	if PipName("Llama_Index") != "llama-index" || PipName("huggingface.hub") != "huggingface-hub" {
		t.Fatal("PipName must normalise like PEP 503")
	}
}

func TestMCPCommandMatchesServerRule(t *testing.T) {
	cases := []struct {
		cmd, args any
		want      string
	}{
		{"npx", []any{"-y", "@modelcontextprotocol/server-filesystem", "/Users/alice/Documents"}, "npx @modelcontextprotocol/server-filesystem"},
		{`C:\Program Files\nodejs\npx.cmd`, []any{"-y", "mcp-server-git"}, "npx.cmd mcp-server-git"},
		{"/usr/local/bin/uvx", []any{"mcp-server-fetch", "--token=sk-secret"}, "uvx mcp-server-fetch"},
		{"python", []any{"/home/alice/srv.py", "--api-key", "live-123"}, "python"}, // the server's rule would keep "live-123"
		{"uvx", []any{"--token", "abc123", "mcp-x"}, "uvx mcp-x"},
		{"node", []any{"ghp_abcdef123", "sk-proj-1"}, "node"},
		{"npx", []any{"-y", "@modelcontextprotocol/server-github"}, "npx @modelcontextprotocol/server-github"},
		{"docker", []any{"run", "-e", "GITHUB_TOKEN=ghp_x", "ghcr.io/github/github-mcp-server"}, "docker run"},
		{"node C:\\tools\\srv.js", nil, "node"},
		{nil, nil, ""},
		{"uvx", []any{"API_KEY=abc", "@scope/pkg@1.2.3"}, "uvx @scope/pkg@1.2.3"},
	}
	for _, c := range cases {
		if got := MCPCommand(c.cmd, c.args); got != c.want {
			t.Errorf("MCPCommand(%v, %v) = %q, want %q", c.cmd, c.args, got, c.want)
		}
	}
}

func TestParseMCPConfigDropsSecrets(t *testing.T) {
	claudeDesktop := `{"mcpServers":{
	  "filesystem":{"command":"npx","args":["-y","@modelcontextprotocol/server-filesystem","/Users/alice/Desktop"]},
	  "github":{"command":"docker","args":["run","-i","--rm","-e","GITHUB_PERSONAL_ACCESS_TOKEN","ghcr.io/github/github-mcp-server"],
	            "env":{"GITHUB_PERSONAL_ACCESS_TOKEN":"ghp_SECRET123"}},
	  "remote":{"type":"http","url":"https://mcp.example.com/sse?key=SECRET456","headers":{"Authorization":"Bearer SECRET789"}}
	}}`
	got, err := ParseMCPConfig([]byte(claudeDesktop))
	want := []AIMCPServer{
		{Name: "filesystem", Command: "npx @modelcontextprotocol/server-filesystem"},
		{Name: "github", Command: "docker run"},
		{Name: "remote"},
	}
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("claude desktop:\n got %+v %v\nwant %+v", got, err, want)
	}
	b, _ := json.Marshal(got)
	for _, secret := range []string{"SECRET", "ghp_", "/Users/alice", "Bearer", "env", "args"} {
		if strings.Contains(string(b), secret) {
			t.Errorf("payload leaks %q: %s", secret, b)
		}
	}

	// VS Code settings.json: JSONC with comments, trailing commas, "mcp.servers"; a URL with // in a string survives.
	vscode := "\xef\xbb\xbf{\n  // editor\n  \"editor.fontSize\": 14, /* block */\n  \"http.proxy\": \"http://proxy:8080\",\n" +
		"  \"mcp\": { \"servers\": { \"shell\": { \"command\": \"bash\", \"args\": [\"-c\", \"echo hi\"], },\n" +
		"  // trailing comment\n  }, },\n}\n"
	got, err = ParseMCPConfig([]byte(vscode))
	if err != nil || !reflect.DeepEqual(got, []AIMCPServer{{Name: "shell", Command: "bash"}}) {
		t.Fatalf("vscode settings: %+v %v", got, err)
	}

	// VS Code mcp.json + Claude Code ~/.claude.json projects (project paths are never kept).
	got, _ = ParseMCPConfig([]byte(`{"servers":{"fetch":{"command":"uvx","args":["mcp-server-fetch"]}},"inputs":[{"id":"k","password":true}]}`))
	if !reflect.DeepEqual(got, []AIMCPServer{{Name: "fetch", Command: "uvx mcp-server-fetch"}}) {
		t.Fatalf("vscode mcp.json: %+v", got)
	}
	got, _ = ParseMCPConfig([]byte(`{"numStartups":5,"mcpServers":{},"projects":{"/home/alice/secret-project":` +
		`{"mcpServers":{"pg":{"command":"npx","args":["@modelcontextprotocol/server-postgres","postgresql://u:pw@db/x"]}},"history":[{"display":"prompt text"}]}}}`))
	if !reflect.DeepEqual(got, []AIMCPServer{{Name: "pg", Command: "npx @modelcontextprotocol/server-postgres"}}) {
		t.Fatalf("claude.json projects: %+v", got)
	}
	if _, err := ParseMCPConfig([]byte("not json")); err == nil {
		t.Fatal("garbage must be an error")
	}
	if got, err := ParseMCPConfig([]byte(`{"mcpServers":{"odd":"just a string"}}`)); err != nil || len(got) != 1 || got[0].Name != "odd" {
		t.Fatalf("non-object server keeps its name only: %+v %v", got, err)
	}
}

func TestParseNvidia(t *testing.T) {
	gpus := "GPU-aaa, NVIDIA GeForce RTX 4090, 24564\nGPU-bbb, NVIDIA A100-SXM4-80GB, [N/A]\n"
	apps := "GPU-aaa, /usr/local/bin/ollama\nGPU-aaa, C:\\Program Files\\Ollama\\ollama.exe\nGPU-aaa, python3\nGPU-bbb, [Not Found]\n"
	got := ParseNvidia(gpus, apps)
	if len(got) != 2 || got[0].Model != "NVIDIA GeForce RTX 4090" || *got[0].VRAMMB != 24564 ||
		!reflect.DeepEqual(got[0].AIProcesses, []string{"ollama", "python3"}) {
		t.Fatalf("gpu 0: %+v", got)
	}
	if got[1].VRAMMB != nil || len(got[1].AIProcesses) != 0 || got[1].AIProcesses == nil {
		t.Fatalf("gpu 1: %+v", got[1])
	}
	b, _ := json.Marshal(got[1])
	if string(b) != `{"model":"NVIDIA A100-SXM4-80GB","vram_mb":null,"ai_processes":[]}` {
		t.Fatalf("gpu json: %s", b)
	}
	if ParseNvidia("", "") != nil {
		t.Fatal("no GPU rows = no GPUs")
	}
}

func TestParsePlistVersion(t *testing.T) {
	for in, want := range map[string]string{"0.5.7\n": "0.5.7", "  1.2  ": "1.2", "": "",
		"The domain/default pair of (x, y) does not exist": ""} {
		if got := ParsePlistVersion(in); got != want {
			t.Errorf("ParsePlistVersion(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestAIMatcherAndInstalls(t *testing.T) {
	m := NewAIMatcher([]AIEntry{
		{Key: "ollama", Match: `^ollama\b`, Publisher: `^ollama\b`},
		{Key: "lmstudio", Match: `^lm[ -]?studio\b`, Publisher: `element labs`},
		{Key: "chatgpt", Match: `^chatgpt\b`, Publisher: `^openai`},
		{Key: "copilot", Match: `^(microsoft )?copilot$|^microsoft 365 copilot`},
		{Key: "bad", Match: `(?<=x)y`}, // RE2 cannot: skipped, not a crash
	})
	cases := []struct {
		in   AIInstall
		want string
	}{
		{AIInstall{Source: "reg", Name: "Ollama version 0.5.7"}, "ollama"},
		{AIInstall{Source: "reg", Name: "LM  Studio 0.3.5"}, "lmstudio"},
		{AIInstall{Source: "reg", Name: "Some Tool", Publisher: "Element Labs Inc."}, "lmstudio"},
		{AIInstall{Source: "appx", Name: "Microsoft.Copilot", Publisher: "CN=Microsoft Corporation, O=Microsoft Corporation"}, "copilot"},
		{AIInstall{Source: "appx", Name: "OpenAI.ChatGPT-Desktop", Publisher: "CN=OpenAI OpCo, LLC, O=OpenAI OpCo"}, "chatgpt"},
		{AIInstall{Source: "appx", Name: "Vendor.Thing", Publisher: `CN="OpenAI OpCo, LLC"`}, "chatgpt"},
		{AIInstall{Source: "reg", Name: "Notepad++"}, ""},
	}
	for _, c := range cases {
		if got := m.MatchInstall(c.in); got != c.want {
			t.Errorf("MatchInstall(%+v) = %q, want %q", c.in, got, c.want)
		}
	}
	out := "reg\x1fOllama version 0.5.7\x1f0.5.7\x1fOllama\x1f\r\nreg\x1fLM Studio\x1f0.3.5\x1fElement Labs\x1falice\r\n" +
		"appx\x1fMicrosoft.Copilot\x1f1.25.0.0\x1fCN=Microsoft Corporation, O=Microsoft Corporation\x1fDESKTOP\\alice,bob\r\ndone\r\n"
	want := []AIInstall{
		{Source: "reg", Name: "Ollama version 0.5.7", Version: "0.5.7", Publisher: "Ollama"},
		{Source: "reg", Name: "LM Studio", Version: "0.3.5", Publisher: "Element Labs", Users: []string{"alice"}},
		{Source: "appx", Name: "Microsoft.Copilot", Version: "1.25.0.0", Publisher: "CN=Microsoft Corporation, O=Microsoft Corporation", Users: []string{"alice", "bob"}},
	}
	if got := ParseWinInstalls(out); !reflect.DeepEqual(got, want) {
		t.Fatalf("ParseWinInstalls:\n got %+v\nwant %+v", got, want)
	}
}

func TestParseCatalogue(t *testing.T) {
	c, err := ParseCatalogue([]byte(`{"version":"2026.12.1","enabled":true,"categories":{},"llm_api_ports":[11434],` +
		`"entries":[{"key":"ollama","name":"Ollama","category":"local_model_server","match":"^ollama\\b","publisher":null,` +
		`"procs":["ollama"],"paths":{"linux":["/usr/local/bin/ollama"]},"ports":[11434],"model_ext":[".gguf"],` +
		`"model_dirs":{"linux":["~/.ollama/models"]},"mcp_paths":{},"domains":[]}]}`))
	if err != nil || !c.On() || c.Entries[0].Key != "ollama" || c.Entries[0].Ports[0] != 11434 ||
		c.Entries[0].ModelDirs["linux"][0] != "~/.ollama/models" || c.Entries[0].Publisher != "" ||
		c.Entries[0].Match != `^ollama\b` {
		t.Fatalf("ParseCatalogue = %+v %v", c, err)
	}
	off, err := ParseCatalogue([]byte(`{"version":"2026.12.1","enabled":false,"entries":[]}`))
	if err != nil || off.On() {
		t.Fatal("AI Discovery off for the tenant = no sweep")
	}
	if _, err := ParseCatalogue([]byte(`{"detail":"Missing bearer api_token"}`)); err == nil {
		t.Fatal("an error reply is not a catalogue")
	}
	var nilCat *AICatalogue
	if nilCat.On() {
		t.Fatal("no catalogue = no sweep")
	}
}
