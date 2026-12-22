package main

import (
	"crypto/ed25519"
	"encoding/base64"
	"reflect"
	"testing"
)

const brTestExt = "aapbdbdomjkkjkaonfhkkikfgjllcleb"

func TestBrowserListKeepsTheOrganizationsValuesAndOnlyRemovesOurs(t *testing.T) {
	existing := map[string]string{"1": "example.org", "9001": "chatgpt.com", "9002": "claude.ai", "9003": "admin-took-it.com"}
	ours := map[string]string{"9001": "chatgpt.com", "9002": "claude.ai", "9003": "was-ours.com"}
	del, add, next := brPlanList(existing, ours, []string{"chatgpt.com", "example.org", "gemini.google.com"})
	if !reflect.DeepEqual(del, []string{"9002"}) {
		t.Fatalf("del %v", del) // claude.ai no longer wanted; 9003 now holds someone else's value: left alone
	}
	if !reflect.DeepEqual(add, map[string]string{"9002": "gemini.google.com"}) {
		t.Fatalf("add %v", add) // example.org is already there (the organization's): not added twice
	}
	if !reflect.DeepEqual(next, map[string]string{"9001": "chatgpt.com", "9002": "gemini.google.com"}) {
		t.Fatalf("next %v", next)
	}
	after := map[string]string{"1": "example.org", "9001": "chatgpt.com", "9002": "gemini.google.com", "9003": "admin-took-it.com"}
	if del, add, next = brPlanList(after, next, nil); len(add) != 0 || len(next) != 0 || !reflect.DeepEqual(del, []string{"9001", "9002"}) {
		t.Fatalf("allow again must remove exactly ours: %v %v %v", del, add, next)
	}
}

func TestBrowserEntriesMustBeSignedAndValid(t *testing.T) {
	pub, priv := actionKeys(t)
	sign := func(w brWant) brWant {
		w.Sig = base64.StdEncoding.EncodeToString(ed25519.Sign(priv, brMessage(w, "tokhash")))
		return w
	}
	good := []brWant{sign(brWant{Kind: brDomain, Value: "chatgpt.com", AssetID: 5}),
		sign(brWant{Kind: brExtension, Value: brTestExt, AssetID: 5})}
	if err := brVerifyAll(good, pub, "tokhash"); err != nil {
		t.Fatal(err)
	}
	moved := good[0]
	moved.Value = "bank.example"
	for _, bad := range [][]brWant{{moved}, {sign(brWant{Kind: brDomain, Value: "*.evil", AssetID: 5})},
		{sign(brWant{Kind: brExtension, Value: `..\x`, AssetID: 5})}} {
		if brVerifyAll(bad, pub, "tokhash") == nil {
			t.Fatalf("must refuse %+v", bad)
		}
	}
	if brVerifyAll(good, pub, "another-agent") == nil {
		t.Fatal("signed for another agent")
	}
}

func TestBrowserResultsSayWhereItIsBlocked(t *testing.T) {
	want := []brWant{{Kind: brDomain, Value: "chatgpt.com"}, {Kind: brExtension, Value: brTestExt},
		{Kind: brExtension, Value: "tool@example.com"}}
	rs := brResults(want, map[string]error{"Chrome": nil, "Edge": nil, "Firefox": nil}, true, "")
	if rs[0].State != "blocked" || rs[0].Detail != "Blocked in Chrome, Edge, Firefox." {
		t.Fatalf("%+v", rs[0])
	}
	if rs[1].State != "blocked" || rs[1].Detail != "Blocked in Chrome, Edge. Firefox: not for this extension." {
		t.Fatalf("%+v", rs[1])
	}
	if rs[2].State != "not_supported" {
		t.Fatalf("%+v", rs[2])
	}
	if rs := brResults(want[:1], nil, false, brTestMacNote); rs[0].State != "not_supported" {
		t.Fatalf("%+v", rs[0])
	}
}
