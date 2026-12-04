//go:build !windows

package collectors

import (
	"bytes"
	"context"
	"os/exec"
	"testing"
	"time"
)

// A timed-out shell whose background child still holds stdout must not freeze the caller.
func TestKillTreeOnTimeoutReturnsPromptly(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/bin/sh", "-c", "sleep 30 & sleep 30")
	KillTreeOnTimeout(cmd)
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out

	start := time.Now()
	err := cmd.Run()
	elapsed := time.Since(start)

	if err == nil {
		t.Fatal("expected an error from a timed-out command")
	}
	if elapsed > 4*time.Second {
		t.Fatalf("Run took %v; the process group was not killed", elapsed)
	}
	if ee, ok := err.(*exec.ExitError); ok && ee.ExitCode() != -1 {
		t.Fatalf("exit code = %d, want -1 (killed)", ee.ExitCode())
	}
}
