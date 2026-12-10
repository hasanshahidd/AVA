package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"sort"
	"strconv"
	"testing"

	"avaagent/collectors"
)

func aiTestCatalogue() *collectors.AICatalogue {
	return &collectors.AICatalogue{Version: "t", Entries: []collectors.AIEntry{
		{Key: "ollama", Name: "Ollama", Category: "local_model_server", Match: `^ollama\b`,
			Procs: []string{"ollama", "ollama app", "ollama_llama_server"}, Ports: []int{11434},
			Paths: map[string][]string{"linux": {"/usr/local/bin/ollama"}}, ModelExt: []string{".gguf"},
			ModelDirs: map[string][]string{"linux": {"~/.ollama/models"}}},
		{Key: "lmstudio", Name: "LM Studio", Category: "local_model_server", Procs: []string{"lm studio", "lms"},
			Ports: []int{1234}, Paths: map[string][]string{"linux": {"~/.lmstudio/bin/lms"}}},
		{Key: "llama-cpp", Name: "llama.cpp / llamafile", Category: "local_model_server", Needles: []string{"llama.cpp"},
			Procs: []string{"llama-server", "server"}},
		{Key: "vllm", Name: "vLLM", Category: "local_model_server", Pip: []string{"vllm"},
			ModelDirs: map[string][]string{"linux": {"~/.cache/huggingface/hub"}}, ModelExt: []string{".safetensors"}},
		{Key: "gpt4all", Name: "GPT4All", Category: "desktop_app", Procs: []string{"gpt4all", "chat"}},
		{Key: "claude", Name: "Claude", Category: "desktop_app", Procs: []string{"claude"},
			Paths: map[string][]string{"mac": {"/Applications/Claude.app"}}},
		{Key: "claude-code", Name: "Claude Code", Category: "coding_tool", Needles: []string{"claude code", "claude-code"},
			Procs: []string{"claude"}, MCPPaths: map[string][]string{"linux": {"~/.claude.json"}}},
		{Key: "github-copilot", Name: "GitHub Copilot", Category: "ide_extension",
			MCPPaths: map[string][]string{"linux": {"~/.config/Code/User/mcp.json"}}},
		{Key: "model-files", Name: "Local model files", Category: "model_file", ModelExt: []string{".gguf", ".safetensors"},
			ModelDirs: map[string][]string{"linux": {"~/.cache/huggingface/hub"}}},
		{Key: "mcp-config", Name: "MCP agent tool config", Category: "mcp_config",
			MCPPaths: map[string][]string{"linux": {"~/.config/Code/User/mcp.json"}}},
		{Key: "py-torch", Name: "PyTorch", Category: "python_library", Pip: []string{"torch"}},
	}}
}

var aiTestHomes = []aiHome{{User: "alice", Dir: "/home/alice"}, {User: "root", Dir: "/root"}}

func TestAIProcKeys(t *testing.T) {
	x := newAIIndex(aiTestCatalogue(), "linux", aiTestHomes)
	cases := []struct {
		p    collectors.AIProc
		want []string
	}{
		{collectors.AIProc{Name: "ollama", Path: "/usr/local/bin/ollama"}, []string{"ollama"}},
		{collectors.AIProc{Name: "ollama"}, []string{"ollama"}},
		{collectors.AIProc{Name: "ollama_llama_se", Path: "/usr/local/lib/ollama/ollama_llama_server"}, []string{"ollama"}},
		{collectors.AIProc{Name: "claude", Path: "/home/alice/.local/bin/claude"}, nil}, // shared name, nothing to tell them apart
		{collectors.AIProc{Name: "claude", Path: "/home/alice/.npm/claude-code/bin/claude"}, []string{"claude-code"}},
		{collectors.AIProc{Name: "server", Path: "/opt/llama.cpp/build/bin/server"}, []string{"llama-cpp"}},
		{collectors.AIProc{Name: "server", Path: "/usr/sbin/server"}, nil}, // generic name alone
		{collectors.AIProc{Name: "chat", Path: "/opt/gpt4all/bin/chat"}, []string{"gpt4all"}},
		{collectors.AIProc{Name: "lms", Path: "/home/alice/.lmstudio/bin/lms"}, []string{"lmstudio"}},
		{collectors.AIProc{Name: "lms", Path: "/usr/bin/lms"}, nil},
		{collectors.AIProc{Name: "bash", Path: "/usr/bin/bash"}, nil},
	}
	for _, c := range cases {
		if got := x.procKeys(c.p); !reflect.DeepEqual(got, c.want) {
			t.Errorf("procKeys(%+v) = %v, want %v", c.p, got, c.want)
		}
	}
	mac := newAIIndex(aiTestCatalogue(), "darwin", []aiHome{{User: "alice", Dir: "/Users/alice"}})
	if got := mac.procKeys(collectors.AIProc{Name: "Claude", Path: "/Applications/Claude.app/Contents/MacOS/Claude"}); !reflect.DeepEqual(got, []string{"claude"}) {
		t.Fatalf("Claude.app process = %v", got)
	}
}

func TestAIExpandAndSharedPaths(t *testing.T) {
	got := aiExpand("linux", "~/.ollama/models", aiTestHomes)
	if len(got) != 2 || got[0].User != "alice" || filepath.ToSlash(got[0].Path) != "/home/alice/.ollama/models" || got[0].Home != "/home/alice" {
		t.Fatalf("~ expansion = %+v", got)
	}
	if got := aiExpand("linux", "/usr/bin/ollama", aiTestHomes); len(got) != 1 || got[0].User != "" {
		t.Fatalf("machine path = %+v", got)
	}
	if got := aiExpand("windows", `%PROGRAMFILES%\x.exe`, aiTestHomes); got != nil {
		t.Fatalf("unknown %%VAR%% must be skipped, got %+v", got)
	}
	if got := aiExpand("windows", `%APPDATA%\Claude\claude_desktop_config.json`, aiTestHomes); len(got) != 2 || got[1].User != "root" {
		t.Fatalf("per-user %%APPDATA%% = %+v", got)
	}
	x := newAIIndex(aiTestCatalogue(), "linux", aiTestHomes)
	owner := map[string]string{}
	for _, o := range x.mcpFiles {
		owner[filepath.ToSlash(o.Path)] = o.key
	}
	if owner["/home/alice/.config/Code/User/mcp.json"] != "mcp-config" || owner["/home/alice/.claude.json"] != "claude-code" {
		t.Fatalf("MCP owners = %v", owner)
	}
	roots := map[string]string{}
	for _, o := range x.modelRoots {
		roots[filepath.ToSlash(o.Path)] = o.key
	}
	if roots["/home/alice/.cache/huggingface/hub"] != "model-files" || roots["/home/alice/.ollama/models"] != "ollama" {
		t.Fatalf("model roots = %v (the shared hub cache is not proof of vLLM)", roots)
	}
}

func TestAIWalkModels(t *testing.T) {
	mk := func(p string, size int) {
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, make([]byte, size), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	home := t.TempDir()
	ol := filepath.Join(home, ".ollama", "models")
	mk(filepath.Join(ol, "manifests", "registry.ollama.ai", "library", "qwen2", "0.5b"), 10)
	mk(filepath.Join(ol, "manifests", "hf.co", "bartowski", "Llama-GGUF", "Q4_K_M"), 10)
	mk(filepath.Join(ol, "blobs", "sha256-abc"), 10)
	got := aiWalkModels(context.Background(), ol, []string{".gguf"}, collectors.RootLabel(ol, home))
	names := []string{}
	for _, m := range got {
		names = append(names, m.Name)
		if m.RootLabel != ".ollama/models" || m.SizeBytes != nil {
			t.Errorf("manifest model %+v", m)
		}
	}
	sort.Strings(names)
	if !reflect.DeepEqual(names, []string{"hf.co/bartowski/Llama-GGUF:Q4_K_M", "qwen2:0.5b"}) {
		t.Fatalf("ollama manifests = %v", names)
	}

	hub := filepath.Join(home, ".cache", "huggingface", "hub")
	mk(filepath.Join(hub, "models--Qwen--Qwen2-0.5B", "snapshots", "abc", "model.safetensors"), 7)
	mk(filepath.Join(hub, "models--Qwen--Qwen2-0.5B", "snapshots", "abc", "config.json"), 3)
	mk(filepath.Join(hub, "a", "b", "c", "d", "too-deep.gguf"), 3)
	got = aiWalkModels(context.Background(), hub, []string{".gguf", ".safetensors"}, "hub")
	if len(got) != 1 || got[0].Name != "Qwen/Qwen2-0.5B/model.safetensors" || got[0].SizeBytes == nil || *got[0].SizeBytes != 7 {
		t.Fatalf("hub models = %+v", got)
	}
	if aiWalkModels(context.Background(), filepath.Join(home, "missing"), []string{".gguf"}, "x") != nil {
		t.Fatal("a missing root has no models")
	}
}

func TestAIAttributeListensAndPayload(t *testing.T) {
	x := newAIIndex(aiTestCatalogue(), "linux", aiTestHomes)
	size := int64(352164041)
	raw := &aiRaw{
		procs: []collectors.AIProc{
			{PID: 10, Name: "ollama", User: "ollama", Path: "/usr/local/bin/ollama"},
			{PID: 11, Name: "bash", User: "alice", Path: "/usr/bin/bash"},
		},
		listens: []collectors.AIListen{
			{Port: 11434, Bind: "0.0.0.0", PID: 10, Proc: "ollama"},
			{Port: 11434, Bind: "::", PID: 10, Proc: "ollama"},
			{Port: 22, Bind: "0.0.0.0", PID: 1, Proc: "sshd"},
			{Port: 1234, Bind: "127.0.0.1", PID: 99, Proc: "docker-proxy"},
		},
		found: []aiFound{
			{key: "py-torch", user: "alice", version: "2.1.0"},
			{key: "ollama", user: "alice", models: []collectors.AIModel{{Name: "qwen2:0.5b", RootLabel: ".ollama/models"}}},
			{key: "mcp-config", user: "alice", mcp: []collectors.AIMCPServer{{Name: "fs", Command: "npx @modelcontextprotocol/server-filesystem"}}},
			{key: "claude-code", user: "alice"},
			{key: "lmstudio", user: "alice"},
		},
	}
	accs := aiAttribute(x, raw, []sw{{Name: "ollama", Version: "0.5.6"}, {Name: "bash", Version: "5"}})
	accs.get("ollama").addModels([]collectors.AIModel{{Name: "qwen2:0.5b", SizeBytes: &size}}) // the API fills the size in
	accs.get("ollama").setVersion("0.5.7", 2)
	accs.get("lmstudio").apiPorts[1234] = true // answered through a container proxy
	aiAttachListens(accs, raw.listens)

	b, err := json.Marshal(aiPayload(x, accs, []collectors.AIGPU{{Model: "NVIDIA RTX 4090", AIProcesses: []string{"ollama"}}}))
	if err != nil {
		t.Fatal(err)
	}
	var p struct {
		Items []map[string]json.RawMessage `json:"ai_items"`
		GPU   []map[string]json.RawMessage `json:"gpu"`
	}
	if err := json.Unmarshal(b, &p); err != nil {
		t.Fatal(err)
	}
	var top map[string]json.RawMessage
	_ = json.Unmarshal(b, &top)
	if len(top) != 2 || top["ai_items"] == nil || top["gpu"] == nil {
		t.Fatalf("top-level keys = %s", b)
	}
	byKey := map[string]map[string]json.RawMessage{}
	for _, it := range p.Items {
		var k string
		_ = json.Unmarshal(it["key"], &k)
		byKey[k] = it
		for f := range it {
			switch f {
			case "key", "name", "version", "running", "users", "listen", "models", "mcp_servers":
			default:
				t.Errorf("field %q is not in the server allow-list (%s)", f, k)
			}
		}
	}
	keys := []string{}
	for k := range byKey {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	if !reflect.DeepEqual(keys, []string{"claude-code", "lmstudio", "mcp-config", "ollama", "py-torch"}) {
		t.Fatalf("items = %v", keys)
	}
	ol := byKey["ollama"]
	want := map[string]string{
		"name": `"Ollama"`, "version": `"0.5.7"`, "running": `true`, "users": `["alice","ollama"]`,
		"listen": `[{"port":11434,"bind":"0.0.0.0"},{"port":11434,"bind":"::"}]`,
		"models": `[{"name":"qwen2:0.5b","size_bytes":352164041,"root_label":".ollama/models"}]`, "mcp_servers": `[]`,
	}
	for f, w := range want {
		if string(ol[f]) != w {
			t.Errorf("ollama.%s = %s, want %s", f, ol[f], w)
		}
	}
	// py-torch: a library has no process (running = null); claude-code: "claude" is shared with Claude
	// Desktop, so not running cannot be told (null); lmstudio: its API answered through a proxy (true).
	checks := []struct{ key, field, want string }{
		{"py-torch", "running", "null"},
		{"py-torch", "version", `"2.1.0"`},
		{"claude-code", "running", "null"},
		{"lmstudio", "running", "true"},
		{"lmstudio", "listen", `[{"port":1234,"bind":"127.0.0.1"}]`},
		{"mcp-config", "mcp_servers", `[{"name":"fs","command":"npx @modelcontextprotocol/server-filesystem"}]`},
	}
	for _, c := range checks {
		if got := string(byKey[c.key][c.field]); got != c.want {
			t.Errorf("%s.%s = %s, want %s", c.key, c.field, got, c.want)
		}
	}
	if string(p.GPU[0]["model"]) != `"NVIDIA RTX 4090"` || string(p.GPU[0]["ai_processes"]) != `["ollama"]` {
		t.Errorf("gpu = %v", p.GPU)
	}

	// Not running and detectable (unique process name) = false, not null.
	accs2 := aiAccs{}
	accs2.get("ollama")
	b, _ = json.Marshal(aiPayload(x, accs2, nil))
	if want := `{"ai_items":[{"key":"ollama","name":"Ollama","running":false,"users":[],"listen":[],"models":[],"mcp_servers":[]}],"gpu":[]}`; string(b) != want {
		t.Fatalf("idle ollama:\n got %s\nwant %s", b, want)
	}
}

func TestAIProbeAPIsLoopback(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("method %s: the sweep must only GET", r.Method)
		}
		switch r.URL.Path {
		case "/api/tags":
			_, _ = w.Write([]byte(`{"models":[{"name":"qwen2:0.5b","size":352164041}]}`))
		case "/api/version":
			_, _ = w.Write([]byte(`{"version":"0.40.21"}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	u, _ := url.Parse(srv.URL)
	port, _ := strconv.Atoi(u.Port())
	cat := aiTestCatalogue()
	cat.Entries[0].Ports = []int{port}
	cat.Entries[1].Ports = []int{port} // LM Studio: not seen, so never probed
	x := newAIIndex(cat, "linux", aiTestHomes)
	accs := aiAccs{}
	aiProbeAPIs(context.Background(), x, accs, nil)
	a := accs["ollama"]
	if a == nil || !a.apiPorts[port] || a.version != "0.40.21" || len(a.models) != 1 || *a.models[0].SizeBytes != 352164041 {
		t.Fatalf("ollama via loopback = %+v", a)
	}
	if accs["lmstudio"] != nil {
		t.Fatal("an OpenAI-shaped port must not create LM Studio on its own")
	}
	if ports := aiAPIPorts([]int{11434}, &aiAcc{pids: map[int]bool{5: true}}, []collectors.AIListen{
		{Port: 11434, PID: 5}, {Port: 9000, PID: 5}, {Port: 9001, PID: 5}, {Port: 9002, PID: 5}, {Port: 9003, PID: 5}, {Port: 80, PID: 6},
	}); !reflect.DeepEqual(ports, []int{11434, 9000, 9001, 9002}) {
		t.Fatalf("api ports = %v", ports)
	}
}

func TestAICoreErrMeansNoBlock(t *testing.T) {
	if (&aiRaw{gpuErr: errors.New("NVML mismatch")}).coreErr() != nil {
		t.Fatal("a GPU failure is not a failed sweep")
	}
	for _, r := range []*aiRaw{{procErr: errors.New("x")}, {listenErr: errors.New("x")}, {installErr: errors.New("x")}} {
		if r.coreErr() == nil {
			t.Fatalf("%+v must fail the sweep", r)
		}
	}
	if collectAINoCatalogue := (*collectors.AICatalogue)(nil); collectAINoCatalogue.On() {
		t.Fatal("no catalogue = no ai block")
	}
}

func TestVenvSitePackagesFromRunningPython(t *testing.T) {
	root := t.TempDir()
	venv := filepath.Join(root, "proj", ".venv")
	bin, sp := filepath.Join(venv, "bin"), filepath.Join(venv, "lib", "python3.12", "site-packages")
	if runtime.GOOS == "windows" {
		bin, sp = filepath.Join(venv, "Scripts"), filepath.Join(venv, "Lib", "site-packages")
	}
	for _, d := range []string{bin, filepath.Join(sp, "openai-2.1.0.dist-info"), filepath.Join(root, "sys", "bin")} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(venv, "pyvenv.cfg"), []byte("home = x\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	procs := []collectors.AIProc{
		{PID: -1, Name: "python", User: `PC\alice`, Path: filepath.Join(bin, "python.exe")},
		{PID: -1, Name: "python", Path: filepath.Join(bin, "python.exe")},             // same venv twice
		{PID: -1, Name: "python", Path: filepath.Join(root, "sys", "bin", "python3")}, // no pyvenv.cfg
		{PID: -1, Name: "node", Path: filepath.Join(bin, "node.exe")},                 // not python
	}
	got := aiVenvSitePackages(runtime.GOOS, procs)
	if len(got) != 1 || got[0].Path != sp || got[0].User != `PC\alice` {
		t.Fatalf("want only %s for alice, got %+v", sp, got)
	}
	idx := &aiIndex{pip: map[string][]string{"openai": {"py-openai"}}}
	found := aiReadSitePkgs(idx, got[0])
	if len(found) != 1 || found[0].key != "py-openai" || found[0].version != "2.1.0" {
		t.Fatalf("want py-openai 2.1.0, got %+v", found)
	}
}
