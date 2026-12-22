//go:build !windows

package main

import (
	"errors"
	"os"

	"avaagent/collectors"
)

// swPosixBlocker: the AI block's Linux/macOS blocker, finding programs by the signed targets instead of the catalogue.
type swPosixBlocker struct {
	posixBlocker
	ts   map[string]swTarget
	list []sw
}

func newSwUnixBlocker(ts map[string]swTarget, list []sw) unixBlocker {
	return swPosixBlocker{ts: ts, list: list}
}

func (b swPosixBlocker) find(keys []string) (unixFound, error) {
	if os.Geteuid() != 0 {
		return unixFound{}, errors.New(blockNeedsRoot)
	}
	ps, err := blockProcs()
	if err != nil {
		return unixFound{}, err
	}
	return swUnixFound(b.ts, keys, ps, b.list), nil
}

func swUnixFound(ts map[string]swTarget, keys []string, ps []collectors.AIProc, list []sw) unixFound {
	exes, pids := swFind(ts, keys, ps, list, swDirFiles)
	return unixFound{exes: exes, pids: pids, unsure: map[string]int{}}
}
