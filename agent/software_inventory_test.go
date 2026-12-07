package main

import "testing"

func TestWindowsListCarriesPublisherPathDateScope(t *testing.T) {
	out := "noise\r\n" + `[{"n":"Google Chrome","v":"131.0","p":"Google LLC","l":"C:\\Program Files\\Google\\Chrome\\Application\\","d":"20241105","s":"machine"},` +
		`{"n":"Zoom","v":"6.2","p":"Zoom","l":"","d":"","s":"per-user"},{"n":"","v":"1"}]`
	list, ok := parseWinSoftware(out)
	if !ok || len(list) != 2 {
		t.Fatalf("got %v %v", ok, list)
	}
	c := list[0]
	if c.Publisher != "Google LLC" || c.InstallLocation != `C:\Program Files\Google\Chrome\Application` || c.InstallDate != "2024-11-05" || c.Scope != "machine" {
		t.Fatalf("chrome row %+v", c)
	}
	if list[1].Scope != "per-user" {
		t.Fatalf("zoom row %+v", list[1])
	}
	if _, ok := parseWinSoftware("garbage"); ok {
		t.Fatal("a failed query must fall back to the old one, not report nothing")
	}
}

func TestLinuxPackagesSkipRemovedAndKeepVendor(t *testing.T) {
	d := parseDpkg("nginx\t1.24\tUbuntu Developers <x@y>\tinstalled\nold\t1\tX\tconfig-files\n")
	if len(d) != 1 || d[0].Publisher != "Ubuntu Developers <x@y>" || d[0].Source != "dpkg" {
		t.Fatalf("dpkg %+v", d)
	}
	r := parseRpm("bash\t5.1\tRed Hat, Inc.\t1700000000\nfoo\t1\t(none)\tx\n")
	if len(r) != 2 || r[0].Publisher != "Red Hat, Inc." || r[0].InstallDate != "2023-11-14" || r[1].Publisher != "" {
		t.Fatalf("rpm %+v", r)
	}
}

func TestMacAppsReadBundlesNotTheOS(t *testing.T) {
	out := `{"SPApplicationsDataType":[` +
		`{"_name":"Slack","version":"4.41","path":"/Applications/Slack.app","obtained_from":"identified_developer","signed_by":["Developer ID Application: Slack Technologies, Inc. (BQR82RBBHL)","Developer ID Certification Authority"],"lastModified":"2024-10-01T10:00:00Z"},` +
		`{"_name":"Safari","path":"/System/Applications/Safari.app","obtained_from":"apple"},` +
		`{"_name":"Notes2","path":"/Users/a/Applications/N.app","obtained_from":"mac_app_store"}]}`
	l := parseMacApps(out)
	if len(l) != 2 || l[0].Publisher != "Slack Technologies, Inc." || l[0].InstallDate != "2024-10-01" || l[0].Scope != "machine" || l[1].Scope != "store app" {
		t.Fatalf("mac %+v", l)
	}
}
