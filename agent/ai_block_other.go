//go:build !windows

package main

import (
	"errors"

	"avaagent/collectors"
)

func blockProcs() ([]collectors.AIProc, error) {
	return nil, errors.New("blocking runs on Windows only")
}
