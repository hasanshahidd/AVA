package main

// newSwUnixBlocker is never used on Windows (swBlockRun takes the Windows path); it keeps one shared swBlockRun.
func newSwUnixBlocker(map[string]swTarget, []sw) unixBlocker { return nil }
