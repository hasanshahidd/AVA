//go:build !windows

package main

func aiWinProfiles() []string { return nil }

func keysWinEnv() []keyEnv { return nil }
