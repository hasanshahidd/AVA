package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"
)

// The shared cases (the agentless reader's test runs the same file through its PowerShell and sh scripts).
type keysCases struct {
	Keys  map[string][2]string `json:"keys"`
	Cases []struct {
		Name  string                       `json:"name"`
		OS    string                       `json:"os"`
		Homes map[string]map[string]string `json:"homes"`
		Env   []struct {
			Scope, User, Name, Value string
		} `json:"env"`
		Etc    string            `json:"etc_environment"`
		Expect []json.RawMessage `json:"expect"`
	} `json:"cases"`
}

func keysLoadCases(t *testing.T) (keysCases, func(string) string) {
	b, err := os.ReadFile(filepath.Join("..", "backend", "tests", "fixtures", "ai_keys_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var c keysCases
	if err := json.Unmarshal(b, &c); err != nil {
		t.Fatal(err)
	}
	var pairs []string
	for name, k := range c.Keys {
		pairs = append(pairs, "${"+name+"}", k[0]+k[1])
	}
	return c, strings.NewReplacer(pairs...).Replace
}

func TestKeysSharedCases(t *testing.T) {
	c, sub := keysLoadCases(t)
	for _, tc := range c.Cases {
		t.Run(tc.Name, func(t *testing.T) {
			root := t.TempDir()
			var homes []aiHome
			for user, files := range tc.Homes {
				for rel, body := range files {
					p := filepath.Join(root, user, filepath.FromSlash(rel))
					_ = os.MkdirAll(filepath.Dir(p), 0o700)
					if err := os.WriteFile(p, []byte(sub(body)), 0o600); err != nil {
						t.Fatal(err)
					}
				}
				homes = append(homes, aiHome{User: user, Dir: filepath.Join(root, user)})
			}
			sort.Slice(homes, func(i, j int) bool { return homes[i].User < homes[j].User })
			var env []keyEnv
			if tc.OS == "windows" {
				for _, e := range tc.Env {
					env = append(env, keyEnv{Scope: e.Scope, User: e.User, Name: e.Name, Value: sub(e.Value)})
				}
			} else {
				etc := filepath.Join(root, "etc_environment")
				_ = os.WriteFile(etc, []byte(sub(tc.Etc)), 0o600)
				env = keysUnixEnv(etc, homes)
			}
			got, _ := json.Marshal(keysScan(tc.OS, homes, env))
			want, _ := json.Marshal(tc.Expect)
			if string(got) != string(want) {
				t.Fatalf("items differ\n got: %s\nwant: %s", got, want)
			}
			for _, k := range c.Keys { // only fingerprints leave the PC
				if strings.Contains(string(got), k[0]+k[1]) {
					t.Fatal("a key itself is in the items")
				}
			}
		})
	}
}

func TestKeysPlaceholder(t *testing.T) {
	for _, k := range []string{"sk-aaaaaaaaaaaaaaaaaaaaaaaa", "sk-proj-your-key-here-123456789", "AIzaxxxxSyABCDEFGHIJKLMNOPQRSTUVWXYZ0"} {
		if p, _ := keysClassify(k); p != "" {
			t.Fatalf("%s must be a placeholder", k)
		}
	}
	if p, _ := keysClassify("sk-ant-oat01-" + strings.Repeat("aB3dE6gH9k", 4)); p != "" {
		t.Fatal("a Claude OAuth token is not an API key")
	}
}

func TestKeysSweep(t *testing.T) {
	const key = "sk-proj-Ab3dE6gH9kLm2nP5qR8sT1vW4yZ7"
	env := "OPENAI_API_KEY=" + key + "\n"
	big := env + strings.Repeat("#", int(keysR.MaxBytes))
	deep := func(n int) string { // a .env n folders below the root
		return strings.Repeat("d/", n-1) + ".env"
	}
	type root struct{ dir, user string }
	cases := []struct {
		name     string
		files    map[string]string
		roots    []root
		maxFiles int
		maxDepth int
		want     []string // "where (relative to the temp dir) scope user"
	}{
		{"project env found", map[string]string{"bankproject/.env": env, "bankproject/app/main.py": "k = '" + key + "'"},
			[]root{{"", ""}}, 100, 6, []string{"bankproject/.env machine ", "bankproject/app/main.py machine "}},
		{"skipped folders", map[string]string{"app/node_modules/x/.env": env, "app/.git/config.json": env,
			"app/.venv/lib/a.py": env, "Windows/a.py": env, "app/Windows/a.py": env},
			[]root{{"", ""}}, 100, 6, []string{"app/Windows/a.py machine "}},
		{"large file skipped", map[string]string{"app/.env": big}, []root{{"", ""}}, 100, 6, nil},
		{"other files and placeholders", map[string]string{"app/notes.md": env, "app/photo.png": env,
			"app/.env.local": "OPENAI_API_KEY=sk-proj-your-key-here-123456789\nGROQ=gsk_aaaaaaaaaaaaaaaaaaaaaaaa\n"},
			[]root{{"", ""}}, 100, 6, nil},
		{"depth cap", map[string]string{deep(6): env, deep(7): env}, []root{{"", ""}}, 100, 6,
			[]string{deep(6) + " machine "}},
		{"file cap", map[string]string{"a/.env": env, "b/.env": env, "c/.env": env, "d/.env": env}, []root{{"", ""}},
			2, 6, []string{"a/.env machine ", "b/.env machine "}},
		{"config files before code", map[string]string{"a/a.py": env, "b/.env": env}, []root{{"", ""}}, 1, 6,
			[]string{"b/.env machine "}},
		{"profile inside a drive root keeps its user; fixed files not twice", map[string]string{
			"Users/alice/work/.env": env, "Users/alice/.env": env, "top/.env": env},
			[]root{{"Users/alice", "alice"}, {"", ""}}, 100, 6,
			[]string{"Users/alice/work/.env user alice", "top/.env machine "}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			tmp, err := os.MkdirTemp("", "k") // short: a long test-named folder could trip the server's path check
			if err != nil {
				t.Fatal(err)
			}
			defer os.RemoveAll(tmp)
			for rel, body := range tc.files {
				p := filepath.Join(tmp, filepath.FromSlash(rel))
				_ = os.MkdirAll(filepath.Dir(p), 0o700)
				if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			var roots []keysSweepRoot
			var homes []aiHome
			for _, r := range tc.roots {
				roots = append(roots, keysSweepRoot{Dir: filepath.Join(tmp, filepath.FromSlash(r.dir)), User: r.user})
				if r.user != "" {
					homes = append(homes, aiHome{User: r.user, Dir: filepath.Join(tmp, filepath.FromSlash(r.dir))})
				}
			}
			items := keysDedupe(keysSweep(roots, keysFixedPaths("windows", homes), tc.maxFiles, tc.maxDepth, time.Minute))
			var got []string
			for _, it := range items {
				rel, _ := filepath.Rel(tmp, it.Where)
				user := ""
				if it.User != nil {
					user = *it.User
				}
				if it.Provider != "openai" || it.Kind != "file" || it.Hint != key[len(key)-4:] || it.App != nil {
					t.Fatalf("bad item %+v", it)
				}
				got = append(got, filepath.ToSlash(rel)+" "+it.Scope+" "+user)
			}
			sort.Strings(got)
			if strings.Join(got, "|") != strings.Join(tc.want, "|") {
				t.Fatalf("got  %q\nwant %q", got, tc.want)
			}
			if b, _ := json.Marshal(items); strings.Contains(string(b), key) {
				t.Fatal("a key itself is in the items")
			}
		})
	}
}

func TestKeysServerRefuses(t *testing.T) {
	for where, refused := range map[string]bool{
		`C:\task-manager-app\.env`:                     false, // "sk-" inside a word is not a key
		`C:\x\sk-proj-abcdefghijklmnop\.env`:           true,
		`C:\x\Ab3dE6gH9kLm2nP5qR8sT1vW4yZ7aB3dE6\a.py`: true,
		`C:\x\` + strings.Repeat("a", 500):             true,
		`C:\Users\HP\AppData\Local\Temp\k123\app\.env`: false,
	} {
		if keysServerRefuses(where) != refused {
			t.Fatalf("%s: refused should be %v", where, refused)
		}
	}
}
