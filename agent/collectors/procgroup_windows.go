//go:build windows

package collectors

import "os/exec"

// KillTreeOnTimeout is a no-op on Windows: shell checks there keep their existing behaviour.
func KillTreeOnTimeout(cmd *exec.Cmd) {}
