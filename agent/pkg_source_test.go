package main

import (
	"errors"
	"os"
	"strings"
	"testing"
)

func TestDpkgRowsNameTheSourcePackage(t *testing.T) {
	d := parseDpkg("libssl3\t3.0.2-0ubuntu1\tUbuntu\tinstalled\topenssl\t3.0.2-0ubuntu1\n")
	if len(d) != 1 || d[0].SourcePackage != "openssl" || d[0].SourceVersion != "3.0.2-0ubuntu1" {
		t.Fatalf("dpkg %+v", d)
	}
}

func TestRpmRowsCarryTheFullVersionSourceAndModule(t *testing.T) {
	r := parseRpm("nodejs\t10.24.0\tRed Hat\t1700000000\t1.module+el8\t1\tnodejs-10.24.0-1.module+el8.src.rpm\tnodejs:10:803:229f\n" +
		"gpg-pubkey\tabc\t(none)\t1700000000\tdef\t(none)\t(none)\t(none)\n")
	if len(r) != 2 {
		t.Fatalf("rpm %+v", r)
	}
	n := r[0]
	if n.Version != "10.24.0" || n.Release != "1.module+el8" || n.Epoch != "1" || n.SourcePackage != "nodejs" ||
		n.SourceVersion != "10.24.0-1.module+el8" || n.Module != "nodejs:10:803:229f" {
		t.Fatalf("nodejs %+v", n)
	}
	if g := r[1]; g.Epoch != "" || g.SourcePackage != "" || g.SourceVersion != "" || g.Module != "" || g.Publisher != "" {
		t.Fatalf("(none) must read as empty: %+v", g)
	}
}

func TestAIResultsSurviveAMissingPortList(t *testing.T) {
	raw := &aiRaw{listenErr: errors.New("listen list: ss and netstat failed")}
	if raw.coreErr() != nil {
		t.Fatal("a missing port list must not drop the other AI results")
	}
	p := raw.withNotes(map[string]any{})
	if p["listen_error"] != "listen list: ss and netstat failed" {
		t.Fatalf("payload %+v", p)
	}
	if _, ok := (&aiRaw{}).withNotes(map[string]any{})["listen_error"]; ok {
		t.Fatal("no note when the list was read")
	}
}

func TestReconNamesTheRunningKernel(t *testing.T) {
	want, err := os.ReadFile("/proc/sys/kernel/osrelease")
	got, _ := recon(nil)["kernel"].(string)
	if err != nil { // not Linux: no kernel field
		if got != "" {
			t.Fatalf("kernel = %q on a system without one", got)
		}
		return
	}
	if got != strings.TrimSpace(string(want)) {
		t.Fatalf("kernel = %q, want %q", got, want)
	}
}
