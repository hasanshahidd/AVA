package main

import "testing"

// A 1.3.3 installed ahead of the fleet must never "update" back to the 1.3.2 the server still advertises.
func TestVersionNewerOnlyGoesUp(t *testing.T) {
	cases := []struct {
		a, b string
		want bool
	}{
		{"1.3.3", "1.3.2", true}, {"1.3.2", "1.3.3", false}, {"1.3.3", "1.3.3", false},
		{"1.10.0", "1.9.9", true}, {"2.0", "1.9.9", true}, {"1.3", "1.3.0", false},
	}
	for _, c := range cases {
		if got := versionNewer(c.a, c.b); got != c.want {
			t.Errorf("versionNewer(%q, %q) = %v, want %v", c.a, c.b, got, c.want)
		}
	}
}
