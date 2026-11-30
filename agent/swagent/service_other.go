//go:build !windows

package main

import "avaagent/collectors"

// systemd owns the lifecycle off Windows; these keep main() portable.
func isWindowsService() bool { return false }

func runService(*collectors.Collector) {}
