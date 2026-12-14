package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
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
