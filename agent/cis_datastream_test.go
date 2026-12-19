package main

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// A 404 on the datastream means the server lacks the benchmark content; every
// rule must say so instead of "rule not present in oscap results".
func TestRunLinuxOscapDatastream404SaysContentMissing(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.NotFound(w, nil)
	}))
	defer srv.Close()
	t.Setenv("AVA_URL", srv.URL)

	jobs := []cisJob{{RunID: 1, Oscap: &cisOscap{Datastream: "ssg-x-ds.xml", Profile: "p", RuleID: "r1"}}}
	res := runLinuxOscap("tok", jobs)

	if len(res) != 1 || res[0].Status != "error" {
		t.Fatalf("want one error result, got %+v", res)
	}
	if !strings.Contains(res[0].Summary, "benchmark content (SCAP datastream) missing on the server") {
		t.Fatalf("summary = %q", res[0].Summary)
	}
}

func TestRunLinuxOscapDatastream500IsNotContentMissing(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer srv.Close()
	t.Setenv("AVA_URL", srv.URL)

	jobs := []cisJob{{RunID: 1, Oscap: &cisOscap{Datastream: "ssg-x-ds.xml", Profile: "p", RuleID: "r1"}}}
	res := runLinuxOscap("tok", jobs)

	if len(res) != 1 || res[0].Status != "error" || strings.Contains(res[0].Summary, "missing on the server") {
		t.Fatalf("got %+v", res)
	}
}
