//go:build !windows

package main

import "runtime"

func goosName() string { return runtime.GOOS }
