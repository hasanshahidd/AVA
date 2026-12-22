// The short notice the person at the PC gets when CAIVA stopped their app (agent 1.5.4, owner decision 21 Dec 2026).
// Best effort: whether it was shown goes back with the result ("notice"); a PC with nobody logged on shows nothing.
package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

const noticeTitle = "Blocked by IT"

func noticeText(name string) string {
	if name == "" {
		name = "An app"
	}
	return name + ": this app was blocked by your IT department."
}

func noticeRun(name string, args ...string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	return exec.CommandContext(ctx, name, args...).Run() == nil
}

// aiNotice: Windows msg.exe to every signed-in session; macOS a notification in the console user's session;
// Linux notify-send in each desktop session that has a user bus.
func aiNotice(name string) bool {
	text := noticeText(name)
	switch runtime.GOOS {
	case "windows":
		return noticeRun("msg", "*", "/TIME:60", text)
	case "darwin":
		out, err := exec.Command("stat", "-f", "%u", "/dev/console").Output()
		uid := strings.TrimSpace(string(out))
		if err != nil || uid == "" || uid == "0" {
			return false
		}
		esc := strings.NewReplacer(`\`, `\\`, `"`, `\"`)
		return noticeRun("launchctl", "asuser", uid, "osascript", "-e",
			`display notification "`+esc.Replace(text)+`" with title "`+noticeTitle+`"`)
	default:
		buses, _ := filepath.Glob("/run/user/*/bus")
		shown := false
		for _, bus := range buses {
			uid := filepath.Base(filepath.Dir(bus))
			if uid == "0" {
				continue
			}
			if _, err := os.Stat(bus); err == nil && noticeRun("sudo", "-n", "-u", "#"+uid, "env",
				"DBUS_SESSION_BUS_ADDRESS=unix:path="+bus, "notify-send", noticeTitle, text) {
				shown = true
			}
		}
		return shown
	}
}
