//go:build windows

package main

import (
	"reflect"
	"sort"
	"testing"

	"golang.org/x/sys/windows/registry"
)

const brTestMacNote = "mac"

// The real registry steps, under HKCU in a test path (writing machine policy needs an admin).
func TestBrowserPolicyWindowsRegistryRoundTrip(t *testing.T) {
	root, base := brWinRoot, brWinBase
	brWinRoot, brWinBase = registry.CURRENT_USER, `SOFTWARE\CAIVA-agent-test`
	defer func() {
		brWinRoot, brWinBase = root, base
		_ = brDelTree(registry.CURRENT_USER, `SOFTWARE\CAIVA-agent-test`)
	}()
	chrome := brWinBase + `\Policies\Google\Chrome\URLBlocklist`
	k, _, err := registry.CreateKey(brWinRoot, chrome, registry.SET_VALUE)
	if err != nil {
		t.Fatal(err)
	}
	_ = k.SetStringValue("1", "example.org") // the organization's own value
	k.Close()
	want := []brWant{{Kind: brDomain, Value: "chatgpt.com"}, {Kind: brExtension, Value: brTestExt}}
	rs := brApply(want, "CAIVA-AI-Block-")
	if rs[0].State != "blocked" || rs[1].State != "blocked" {
		t.Fatalf("%+v", rs)
	}
	if got := brValues(t, chrome); !reflect.DeepEqual(got, []string{"1=example.org", "9001=chatgpt.com"}) {
		t.Fatalf("chrome %v", got)
	}
	if got := brValues(t, brWinBase+`\Policies\Microsoft\Edge\ExtensionInstallBlocklist`); !reflect.DeepEqual(got, []string{"9001=" + brTestExt}) {
		t.Fatalf("edge %v", got)
	}
	if got := brValues(t, brWinBase+`\Policies\Mozilla\Firefox\WebsiteFilter\Block`); len(got) != 2 {
		t.Fatalf("firefox %v", got)
	}
	brApply(nil, "CAIVA-AI-Block-") // allow again: only ours go
	if got := brValues(t, chrome); !reflect.DeepEqual(got, []string{"1=example.org"}) {
		t.Fatalf("after allow %v", got)
	}
	if _, err := registry.OpenKey(brWinRoot, brWinBase+`\CAIVA-AI-Block-browser`, registry.QUERY_VALUE); err == nil {
		t.Fatal("the record of ours must be gone")
	}
}

func brValues(t *testing.T, path string) []string {
	k, err := registry.OpenKey(brWinRoot, path, registry.QUERY_VALUE)
	if err != nil {
		return nil
	}
	defer k.Close()
	names, _ := k.ReadValueNames(-1)
	var out []string
	for _, n := range names {
		v, _, _ := k.GetStringValue(n)
		out = append(out, n+"="+v)
	}
	sort.Strings(out)
	return out
}

func brDelTree(root registry.Key, path string) error {
	k, err := registry.OpenKey(root, path, registry.ENUMERATE_SUB_KEYS)
	if err == nil {
		subs, _ := k.ReadSubKeyNames(-1)
		k.Close()
		for _, s := range subs {
			_ = brDelTree(root, path+`\`+s)
		}
	}
	return registry.DeleteKey(root, path)
}
