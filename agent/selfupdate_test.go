package main

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"strconv"
	"testing"
)

// 1.3.2 read only the first 1 MiB of the new binary and swapped in a crashing file (5 Dec 2026).
func TestGetBinaryReadsTheWholeFile(t *testing.T) {
	want := bytes.Repeat([]byte("x"), 3<<20)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.Write(want) }))
	defer srv.Close()
	got, err := getBinary(srv.URL)
	if err != nil || len(got) != len(want) {
		t.Fatalf("got %d bytes, err %v; want %d", len(got), err, len(want))
	}
}

func TestGetBinaryRejectsAShortBody(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Length", strconv.Itoa(3<<20))
		w.Write(bytes.Repeat([]byte("x"), 1<<20)) // the connection closes before the advertised length
	}))
	defer srv.Close()
	if _, err := getBinary(srv.URL); err == nil {
		t.Fatal("a truncated download must be an error, never swapped in")
	}
}
