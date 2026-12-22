//go:build windows

package main

import (
	"errors"
	"io/fs"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"

	"avaagent/collectors"
)

// blockProcs lists the running processes natively (PID, image name, full path): Get-Process with paths takes
// 30 s or more on a busy PC, too slow to stop a tool promptly. A path that cannot be read stays empty.
func blockProcs() ([]collectors.AIProc, error) {
	snap, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return nil, err
	}
	defer windows.CloseHandle(snap)
	var e windows.ProcessEntry32
	e.Size = uint32(unsafe.Sizeof(e))
	var out []collectors.AIProc
	for err = windows.Process32First(snap, &e); err == nil; err = windows.Process32Next(snap, &e) {
		p := collectors.AIProc{PID: int(e.ProcessID), Name: windows.UTF16ToString(e.ExeFile[:])}
		if h, herr := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, e.ProcessID); herr == nil {
			buf := make([]uint16, windows.MAX_LONG_PATH)
			n := uint32(len(buf))
			if windows.QueryFullProcessImageName(h, 0, &buf[0], &n) == nil {
				p.Path = windows.UTF16ToString(buf[:n])
			}
			windows.CloseHandle(h)
		}
		out = append(out, p)
	}
	return out, nil
}

// posixBlocker is the Linux/macOS blocker (ai_block_other.go); on Windows it is never used.
type posixBlocker struct{ err error }

func newPosixBlocker(string) (posixBlocker, error) {
	return posixBlocker{}, errors.New("not Linux or macOS")
}
func (posixBlocker) find([]string) (unixFound, error) {
	return unixFound{}, errors.New("not Linux or macOS")
}
func (posixBlocker) stop([]int)                       {}
func (posixBlocker) mode(string) (fs.FileMode, error) { return 0, errors.New("not Linux or macOS") }
func (posixBlocker) chmod(string, fs.FileMode) error  { return errors.New("not Linux or macOS") }

// agentPrivileged: the agent runs elevated (LocalSystem, as the installer sets it up, or "Run as administrator").
func agentPrivileged() bool { return windows.GetCurrentProcessToken().IsElevated() }

// actionStop ends each process (TerminateProcess); one that already ended is fine.
func actionStop(pids []int) {
	for _, pid := range pids {
		_ = winBlocker{}.kill(pid)
	}
	time.Sleep(actionCheckAfter)
}
