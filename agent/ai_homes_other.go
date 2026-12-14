//go:build !windows

package main

import "io/fs"

func aiWinProfiles() []string { return nil }

func keysWinEnv() []keyEnv { return nil }

const keysIrregularOK fs.FileMode = 0

func keysCloudOnly(fs.DirEntry) bool { return false }

func keysFixedDrives() []string { return nil }
