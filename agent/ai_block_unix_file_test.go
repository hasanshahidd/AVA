//go:build !windows

package main

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"

	"avaagent/collectors"
)

// LM Studio's only Linux program is "lms" (too short to match by name). The catalogue's exact install FILE is the
// tool itself, so it is taken; a non-program file at a catalogue path, or a short name inside a folder, never is.
func TestBlockInstallExesTakesTheExactCatalogueProgramEvenWithAShortName(t *testing.T) {
	dir := t.TempDir()
	lms := filepath.Join(dir, ".lmstudio", "bin", "lms")
	if err := os.MkdirAll(filepath.Dir(lms), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(lms, []byte("x"), 0o755); err != nil {
		t.Fatal(err)
	}
	e := &collectors.AIEntry{Key: "lmstudio", Procs: []string{"lm studio", "lms"}}
	if got := blockInstallExes(lms, e); !reflect.DeepEqual(got, []string{lms}) {
		t.Fatalf("exact program: got %v", got)
	}

	cfg := filepath.Join(dir, ".tool.json")
	if err := os.WriteFile(cfg, []byte("{}"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := blockInstallExes(cfg, &collectors.AIEntry{Key: "tool", Procs: []string{"tool"}}); len(got) != 0 {
		t.Fatalf("a config file at a catalogue path was taken: %v", got)
	}

	if got := blockInstallExes(filepath.Dir(lms), e); len(got) != 0 {
		t.Fatalf("a short name inside a folder location was taken: %v", got)
	}

	named := filepath.Join(dir, "goose", "goose")
	_ = os.MkdirAll(filepath.Dir(named), 0o755)
	_ = os.WriteFile(named, []byte("x"), 0o755)
	if got := blockInstallExes(named, &collectors.AIEntry{Key: "goose", Procs: []string{"goose"}}); !reflect.DeepEqual(got, []string{named}) {
		t.Fatalf("an exact file that also matches by name must be listed once: %v", got)
	}
}
