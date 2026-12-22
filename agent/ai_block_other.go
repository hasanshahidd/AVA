//go:build !windows

package main

import (
	"context"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"syscall"
	"time"

	"avaagent/collectors"
)

const (
	blockStopGrace = 5 * time.Second
	blockStopPoll  = 200 * time.Millisecond
)

func blockProcs() ([]collectors.AIProc, error) {
	ctx, cancel := context.WithTimeout(context.Background(), aiSweepTimeout)
	defer cancel()
	return aiProcesses(ctx, runtime.GOOS)
}

// posixBlocker: the real Linux/macOS blocker. idx nil = unblock only (or err says why blocking cannot run).
type posixBlocker struct {
	idx *aiIndex
	err error
}

func newPosixBlocker(apiToken string) (posixBlocker, error) {
	if os.Geteuid() != 0 {
		return posixBlocker{}, errors.New(blockNeedsRoot)
	}
	ctx, cancel := context.WithTimeout(context.Background(), aiSweepTimeout)
	defer cancel()
	cat := aiLoadCatalogue(ctx, apiToken)
	if !cat.On() {
		return posixBlocker{}, errors.New("the AI catalogue is not available on this computer (AI discovery may be off)")
	}
	return posixBlocker{idx: newAIIndex(cat, runtime.GOOS, aiHomes(runtime.GOOS))}, nil
}

func (b posixBlocker) find(keys []string) (unixFound, error) {
	if b.err != nil {
		return unixFound{}, b.err
	}
	if b.idx == nil {
		return unixFound{}, errors.New("no catalogue")
	}
	ps, err := blockProcs()
	if err != nil {
		return unixFound{}, err
	}
	return blockFindUnix(b.idx, keys, ps, os.Getpid()), nil
}

// stop sends TERM to every process, waits up to 5 s, then KILLs what is left.
func (posixBlocker) stop(pids []int) {
	var alive []int
	for _, pid := range pids {
		if pid > 1 && syscall.Kill(pid, syscall.SIGTERM) == nil {
			alive = append(alive, pid)
		}
	}
	for end := time.Now().Add(blockStopGrace); len(alive) > 0 && time.Now().Before(end); {
		time.Sleep(blockStopPoll)
		left := alive[:0]
		for _, pid := range alive {
			if syscall.Kill(pid, 0) == nil {
				left = append(left, pid)
			}
		}
		alive = left
	}
	for _, pid := range alive {
		_ = syscall.Kill(pid, syscall.SIGKILL)
	}
}

// blockOpen opens the file itself: no link anywhere in its path, not a system file, a regular file with one name
// (a hard link would change another program too). The open file is what gets changed, so a swap after the check
// cannot redirect it.
func blockOpen(path string) (*os.File, fs.FileMode, error) {
	if real, err := filepath.EvalSymlinks(path); err != nil {
		return nil, 0, err
	} else if real != filepath.Clean(path) {
		return nil, 0, errors.New("its path goes through a link")
	}
	if !blockSafeUnix(path) {
		return nil, 0, errors.New("a system file")
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, 0, err
	}
	fi, err := f.Stat()
	if err != nil {
		f.Close()
		return nil, 0, err
	}
	if !fi.Mode().IsRegular() {
		f.Close()
		return nil, 0, errors.New("not a regular file")
	}
	if st, ok := fi.Sys().(*syscall.Stat_t); ok && uint64(st.Nlink) > 1 {
		f.Close()
		return nil, 0, errors.New("the file is linked to another name")
	}
	return f, fi.Mode() & blockModeBits, nil
}

func (posixBlocker) mode(path string) (fs.FileMode, error) {
	f, m, err := blockOpen(path)
	if err != nil {
		return 0, err
	}
	f.Close()
	return m, nil
}

func (posixBlocker) chmod(path string, m fs.FileMode) error {
	f, _, err := blockOpen(path)
	if err != nil {
		return err
	}
	defer f.Close()
	return f.Chmod(m)
}

// agentPrivileged: the agent runs as root.
func agentPrivileged() bool { return os.Geteuid() == 0 }

// actionStop sends TERM, waits up to 5 s, then KILLs what is left.
func actionStop(pids []int) { posixBlocker{}.stop(pids) }
