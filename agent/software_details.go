package main

import (
	_ "embed"
	"fmt"
	"runtime"
	"time"

	"avaagent/collectors"
)

// The in-depth read of every installed program (details/*). The credentialed scan runs the same files, so the
// server reads one shape whichever way the facts came in.
//
//go:embed details/windows.ps1
var detailsWindows string

//go:embed details/linux.sh
var detailsLinux string

//go:embed details/macos.sh
var detailsMac string

const (
	detailsEvery   = 6 * time.Hour   // programs change slowly; the hourly report still carries the list itself
	detailsTimeout = 4 * time.Minute // the scripts budget themselves below this
)

var lastDetails time.Time

func detailsScript(goos string) (shell, script string) {
	switch goos {
	case "windows":
		return "powershell", detailsWindows
	case "linux":
		return "sh", detailsLinux
	case "darwin":
		return "sh", detailsMac
	}
	return "", ""
}

// detailsRun reads every program in depth at most once per detailsEvery and sends the raw output.
func detailsRun(apiToken string) {
	if !lastDetails.IsZero() && time.Since(lastDetails) < detailsEvery {
		return
	}
	shell, script := detailsScript(runtime.GOOS)
	if script == "" {
		return
	}
	lastDetails = time.Now()
	var out string
	var err error
	if shell == "powershell" {
		out, err = collectors.PowerShell(detailsTimeout, nil, script)
	} else {
		out, err = collectors.Exec(detailsTimeout, nil, "sh", "-c", script)
	}
	if out == "" {
		fmt.Printf("software details: nothing read (%v)\n", err)
		return
	}
	_, code, perr := post(base()+"/api/agents/software-details", apiToken, map[string]any{"os": runtime.GOOS, "raw": out})
	if perr != nil || code != 200 {
		fmt.Printf("software details: not sent (%d %v), retrying next report\n", code, perr)
		lastDetails = time.Time{}
		return
	}
	fmt.Printf("software details: %d KB sent in %s\n", len(out)/1024, time.Since(lastDetails).Round(time.Second))
}
