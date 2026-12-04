//go:build !windows

package collectors

import (
	"errors"
	"os"
	"os/exec"
	"syscall"
	"time"
)

// shellWaitDelay caps how long Wait lingers on a pipe a stray grandchild still holds.
const shellWaitDelay = 5 * time.Second

// KillTreeOnTimeout makes a CommandContext command's timeout kill the shell AND
// everything it spawned. Without it only `sh` dies; an orphan child (e.g. `find /`)
// keeps the stdout pipe open and Wait blocks until that child finishes on its own.
// Call before Start/Run; cmd must come from exec.CommandContext.
func KillTreeOnTimeout(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error {
		err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		if errors.Is(err, syscall.ESRCH) {
			return os.ErrProcessDone
		}
		return err
	}
	cmd.WaitDelay = shellWaitDelay
}
