package main

import (
	"os"
	"path/filepath"
	"testing"
)

// The OS agent's Machine-level AVA_URL / AVA_ENROLL must not override this agent's own installer config.
func TestOwnConfigWinsOverInheritedEnv(t *testing.T) {
	dir := t.TempDir()
	cfg := `{"URL":"https://caiva.example","Tenant":"ava","Enroll":"enr_own_token"}`
	if err := os.WriteFile(filepath.Join(dir, "config.json"), []byte(cfg), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("AVA_URL", "https://os-agent.example")
	t.Setenv("AVA_ENROLL", "enr_spent_os_agent_token")
	t.Setenv("AVA_TENANT", "")
	loadConfigFrom(dir)
	if got := os.Getenv("AVA_URL"); got != "https://caiva.example" {
		t.Fatalf("AVA_URL = %q, want the agent's own config", got)
	}
	if got := os.Getenv("AVA_ENROLL"); got != "enr_own_token" {
		t.Fatalf("AVA_ENROLL = %q, want the agent's own token", got)
	}
	if got := os.Getenv("AVA_TENANT"); got != "ava" {
		t.Fatalf("AVA_TENANT = %q", got)
	}
}

// No config.json (dry run, or a Linux unit that bakes env): inherited env is left alone.
func TestNoConfigKeepsEnv(t *testing.T) {
	t.Setenv("AVA_URL", "https://from-env.example")
	loadConfigFrom(t.TempDir())
	if got := os.Getenv("AVA_URL"); got != "https://from-env.example" {
		t.Fatalf("AVA_URL = %q", got)
	}
}
