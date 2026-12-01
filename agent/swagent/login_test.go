package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"testing"

	"avaagent/collectors"
)

func readConfig(t *testing.T, p string) collectors.Config {
	t.Helper()
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	if len(b) >= 3 && b[0] == 0xef && b[1] == 0xbb && b[2] == 0xbf {
		t.Fatal("local.json has a BOM")
	}
	var c collectors.Config
	if err := json.Unmarshal(b, &c); err != nil {
		t.Fatalf("local.json is not what the collectors read: %v", err)
	}
	return c
}

// Option B, no prompt anywhere: the agent fetches the bound login with its own token and writes local.json,
// which the collectors read as their login; 0600 on POSIX; the same reply again changes nothing.
func TestSavedLoginFetchedIntoLocalJSON(t *testing.T) {
	var gotAuth string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotAuth = r.Header.Get("Authorization")
		if r.URL.Path != "/api/agents/software-agents/login" {
			w.WriteHeader(404)
			return
		}
		_, _ = w.Write([]byte(`{"user":"caiva_ro","password":"s3cr\"et","host":"127.0.0.1","port":5433,"database":"postgres"}`))
	}))
	defer srv.Close()
	t.Setenv("AVA_URL", srv.URL)
	dir := t.TempDir()
	fetchSavedLogin("aak_test", dir)
	if gotAuth != "Bearer aak_test" {
		t.Fatalf("auth header %q", gotAuth)
	}
	p := filepath.Join(dir, "local.json")
	c := readConfig(t, p)
	if c.User != "caiva_ro" || c.Password != `s3cr"et` || c.Port != 5433 || c.Host != "127.0.0.1" || c.Database != "postgres" {
		t.Fatalf("config %+v", c)
	}
	if runtime.GOOS != "windows" {
		if fi, _ := os.Stat(p); fi.Mode().Perm() != 0o600 {
			t.Fatalf("mode %v", fi.Mode().Perm())
		}
	}
	b, _ := os.ReadFile(p)
	if changed, err := writeFetchedLogin(p, []byte(`{"user":"caiva_ro","password":"s3cr\"et","host":"127.0.0.1","port":5433,"database":"postgres"}`)); err != nil || changed {
		t.Fatalf("rewrite of the same login: changed=%v err=%v", changed, err)
	}
	if b2, _ := os.ReadFile(p); string(b) != string(b2) {
		t.Fatal("file changed")
	}
}

// When CAIVA no longer binds a saved login (403), only a fetched copy is removed; a login typed on the server
// (option A, no "source" mark) is kept.
func TestUnboundLoginRemovesOnlyTheFetchedCopy(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(403) }))
	defer srv.Close()
	t.Setenv("AVA_URL", srv.URL)

	typed := t.TempDir()
	if err := os.WriteFile(filepath.Join(typed, "local.json"), []byte(`{"user":"typed","password":"x"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	fetchSavedLogin("aak_test", typed)
	if c := readConfig(t, filepath.Join(typed, "local.json")); c.User != "typed" {
		t.Fatal("a login typed on the server was touched")
	}

	fetched := t.TempDir()
	if _, err := writeFetchedLogin(filepath.Join(fetched, "local.json"), []byte(`{"user":"u","password":"p"}`)); err != nil {
		t.Fatal(err)
	}
	fetchSavedLogin("aak_test", fetched)
	if _, err := os.Stat(filepath.Join(fetched, "local.json")); !os.IsNotExist(err) {
		t.Fatal("the fetched copy should be gone")
	}
}

func TestFetchedLoginRejectsAReplyWithoutUser(t *testing.T) {
	if _, err := writeFetchedLogin(filepath.Join(t.TempDir(), "local.json"), []byte(`{"password":"p"}`)); err == nil {
		t.Fatal("expected an error")
	}
}
