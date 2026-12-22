//go:build !windows

package main

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const brTestMacNote = brMacNote

func TestBrowserPolicyLinuxFilesAreOursOnly(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("linux files")
	}
	old := brRoot
	brRoot = t.TempDir()
	defer func() { brRoot = old }()
	for _, d := range []string{"opt/google/chrome", "usr/bin/firefox", "etc/opt/chrome/policies/managed"} {
		_ = os.MkdirAll(filepath.Join(brRoot, d), 0o755)
	}
	org := filepath.Join(brRoot, "etc/opt/chrome/policies/managed/bank.json")
	_ = os.WriteFile(org, []byte(`{"ExtensionInstallBlocklist":["*"]}`), 0o644)
	rs := brApply([]brWant{{Kind: brDomain, Value: "chatgpt.com"}}, "CAIVA-AI-Block-")
	if rs[0].State != "blocked" || rs[0].Detail != "Blocked in Chrome, Firefox." {
		t.Fatalf("%+v", rs)
	}
	ours, _ := os.ReadFile(filepath.Join(brRoot, "etc/opt/chrome/policies/managed/caiva-ai-block.json"))
	ff, _ := os.ReadFile(filepath.Join(brRoot, "etc/firefox/policies/policies.json"))
	if !strings.Contains(string(ours), "chatgpt.com") || !strings.Contains(string(ff), "*://*.chatgpt.com/*") ||
		strings.Contains(string(ours), "ExtensionInstallBlocklist") { // no empty list of ours over the bank's
		t.Fatalf("%s %s", ours, ff)
	}
	// the bank sets the same policy in its own file: ours is not written (Chrome would keep only one of them)
	_ = os.WriteFile(org, []byte(`{"URLBlocklist":["example.org"]}`), 0o644)
	if rs := brApply([]brWant{{Kind: brDomain, Value: "chatgpt.com"}}, "CAIVA-AI-Block-"); rs[0].Detail !=
		"Blocked in Firefox. Not in Chrome (it has its own URLBlocklist policy; add these there)." {
		t.Fatalf("%+v", rs)
	}
	if _, err := os.Stat(filepath.Join(brRoot, "etc/opt/chrome/policies/managed/caiva-ai-block.json")); err == nil {
		t.Fatal("ours must not stay beside the bank's own URLBlocklist")
	}
	if _, err := os.Stat(filepath.Join(brRoot, "etc/opt/edge/policies/managed")); err == nil {
		t.Fatal("no Edge here: nothing written for it")
	}
	brApply(nil, "CAIVA-AI-Block-")
	if _, err := os.Stat(filepath.Join(brRoot, "etc/firefox/policies/policies.json")); err == nil {
		t.Fatal("our Firefox file must go")
	}
	if _, err := os.Stat(org); err != nil {
		t.Fatal("the organization's file must stay")
	}
	// someone else's Firefox policy file is never replaced
	_ = os.WriteFile(filepath.Join(brRoot, "etc/firefox/policies/policies.json"), []byte(`{"policies":{}}`), 0o644)
	if rs := brApply([]brWant{{Kind: brDomain, Value: "chatgpt.com"}}, "CAIVA-AI-Block-"); !strings.Contains(rs[0].Detail, "own policy file") {
		t.Fatalf("%+v", rs)
	}
}
