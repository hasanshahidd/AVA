package main

// Browser policy (1.5.4): websites and browser extensions the organization rejected are blocked in the browsers on this
// PC through the browsers' own enterprise policy, never by touching the browser itself:
//   - Chrome, Edge (and Chromium on Linux): URLBlocklist (a site and its subdomains) and ExtensionInstallBlocklist
//     (an extension id: a blocked extension is disabled at the browser's next policy refresh);
//   - Firefox: WebsiteFilter (sites); Firefox extensions are not blocked in this version;
//   - macOS: Chrome / Edge take policy only from a device-management profile, so nothing is changed ("needs MDM").
// The server sends the PC's whole list ("br_block"), each entry signed for this agent. What CAIVA added is recorded on
// the PC itself (Windows: a registry value; Linux: our own policy files), so the agentless login, which runs the same
// steps (software_enforce/scripts), finds and undoes exactly the same values. Values set by the organization's own
// policy are never changed or removed.

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	brExtension = "extension"
	brDomain    = "domain"
	brFirstName = 9001 // Windows list policies are numbered values: ours start here, after the organization's
)

type brWant struct {
	Kind    string `json:"kind"`
	Value   string `json:"value"`
	AssetID int    `json:"asset_id"`
	Sig     string `json:"sig"`
}

type brResult struct {
	Kind   string `json:"kind"`
	Value  string `json:"value"`
	State  string `json:"state"`
	Detail string `json:"detail,omitempty"`
}

var (
	brChromiumID = regexp.MustCompile(`^[a-p]{32}$`)
	brFirefoxID  = regexp.MustCompile(`^(\{[0-9a-f-]{36}\}|[a-z0-9._+-]{1,80}@[a-z0-9.-]{1,80})$`)
	brHost       = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$`)
)

// brValid: the value reads as what its kind says (checked again here, the server checks it too).
func brValid(kind, v string) bool {
	switch kind {
	case brExtension:
		return brChromiumID.MatchString(v) || brFirefoxID.MatchString(v)
	case brDomain:
		return len(v) <= 253 && brHost.MatchString(v)
	}
	return false
}

func brMessage(w brWant, tokenHash string) []byte {
	return []byte(strings.Join([]string{"caiva-br-block-v1", tokenHash, strconv.Itoa(w.AssetID), w.Kind, w.Value}, "|"))
}

// brVerifyAll: every entry is signed for this agent and valid; any that is not stops the pass (a dropped entry
// would otherwise be unblocked).
func brVerifyAll(want []brWant, pub ed25519.PublicKey, tokenHash string) error {
	if len(want) > 0 && len(pub) != ed25519.PublicKeySize {
		return errors.New("no signing key from the server yet")
	}
	for _, w := range want {
		sig, err := base64.StdEncoding.DecodeString(w.Sig)
		if err != nil || !ed25519.Verify(pub, brMessage(w, tokenHash), sig) {
			return fmt.Errorf("%s %s: the signature does not check out", w.Kind, w.Value)
		}
		if !brValid(w.Kind, w.Value) {
			return fmt.Errorf("%s %s: not a valid value", w.Kind, w.Value)
		}
	}
	return nil
}

// brLists: the wanted values per policy list. Chromium ids go to Chrome / Edge, Firefox-style ids are left out
// (reported), domains go to every browser.
func brLists(want []brWant) (chromiumExt, domains []string) {
	for _, w := range want {
		switch {
		case w.Kind == brDomain:
			domains = append(domains, w.Value)
		case brChromiumID.MatchString(w.Value):
			chromiumExt = append(chromiumExt, w.Value)
		}
	}
	sort.Strings(chromiumExt)
	sort.Strings(domains)
	return chromiumExt, domains
}

// brFirefoxPatterns: Firefox WebsiteFilter patterns for a site and its subdomains.
func brFirefoxPatterns(domains []string) []string {
	var out []string
	for _, d := range domains {
		out = append(out, "*://"+d+"/*", "*://*."+d+"/*")
	}
	return out
}

// brPlanList: one numbered list policy (Windows). existing: value name -> data now; ours: the names CAIVA added
// earlier (with the data it wrote). Returns the values to delete (ours, no longer wanted, still holding our data) and
// to add (wanted, not present under any name), the latter at free names from 9001 up, and the new record of ours.
func brPlanList(existing, ours map[string]string, wanted []string) (del []string, add map[string]string, next map[string]string) {
	want := map[string]bool{}
	for _, w := range wanted {
		want[w] = true
	}
	next, add = map[string]string{}, map[string]string{}
	for name, data := range ours {
		if existing[name] != data { // gone, or changed by someone else: not ours any more
			continue
		}
		if want[data] {
			next[name] = data
		} else {
			del = append(del, name)
		}
	}
	have := map[string]bool{}
	for name, data := range existing {
		if !brHas(del, name) {
			have[data] = true
		}
	}
	n := brFirstName
	for _, w := range wanted {
		if have[w] {
			continue
		}
		for {
			name := strconv.Itoa(n)
			n++
			if _, used := existing[name]; !used || brHas(del, name) { // a name freed in this pass is reused (deleted first)
				add[name], next[name] = w, w
				break
			}
		}
		have[w] = true
	}
	sort.Strings(del)
	return del, add, next
}

func brHas(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}

// brResults: one result per wanted entry from what each browser did (where: browser -> error or nil, "" if absent).
func brResults(want []brWant, done map[string]error, firefox bool, osNote string) []brResult {
	var out []brResult
	for _, w := range want {
		r := brResult{Kind: w.Kind, Value: w.Value}
		var ok, bad []string
		for _, b := range brSorted(done) {
			if b == "Firefox" && w.Kind == brExtension {
				continue
			}
			if done[b] == nil {
				ok = append(ok, b)
			} else {
				bad = append(bad, b+" ("+done[b].Error()+")")
			}
		}
		switch {
		case osNote != "":
			r.State, r.Detail = "not_supported", osNote
		case w.Kind == brExtension && !brChromiumID.MatchString(w.Value):
			r.State, r.Detail = "not_supported", "Firefox extensions are not blocked in this version."
		case len(ok) == 0 && len(bad) == 0:
			r.State, r.Detail = "not_found", "No Chrome, Edge or Firefox on this PC."
		case len(bad) > 0 && len(ok) == 0:
			r.State, r.Detail = "failed", "Not blocked: "+strings.Join(bad, "; ")+"."
		default:
			r.State, r.Detail = "blocked", "Blocked in "+strings.Join(ok, ", ")+"."
			if len(bad) > 0 {
				r.Detail += " Not in " + strings.Join(bad, "; ") + "."
			}
			if w.Kind == brExtension && firefox {
				r.Detail += " Firefox: not for this extension."
			}
		}
		out = append(out, r)
	}
	return out
}

func brSorted(m map[string]error) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

var (
	brMu     sync.Mutex
	brLast   string
	brLastAt time.Time
)

// brRun: apply the server's list (nil = the server said nothing: change nothing), at most every 5 minutes unless the
// list changed, and report per entry.
func brRun(apiToken string, want []brWant, serverKey string) {
	brMu.Lock()
	defer brMu.Unlock()
	h := sha256.New()
	for _, w := range want {
		fmt.Fprintf(h, "%s|%s|%s\n", w.Kind, w.Value, w.Sig)
	}
	sig := hex.EncodeToString(h.Sum(nil))
	if sig == brLast && time.Since(brLastAt) < blockEvery {
		return
	}
	pub, _ := actionKey(serverKey)
	sum := sha256.Sum256([]byte(apiToken))
	if err := brVerifyAll(want, pub, hex.EncodeToString(sum[:])); err != nil {
		fmt.Fprintln(os.Stderr, "Browser block: nothing changed:", err)
		return
	}
	if !agentPrivileged() {
		if len(want) > 0 {
			var rs []brResult
			for _, w := range want {
				rs = append(rs, brResult{Kind: w.Kind, Value: w.Value, State: "needs_admin", Detail: actionNeedsAdmin})
			}
			brPost(apiToken, rs)
		}
		brLast, brLastAt = sig, time.Now()
		return
	}
	results := brApply(want, blockRulePrefix)
	if !brPost(apiToken, results) { // also when empty: the server then marks what was removed
		return
	}
	brLast, brLastAt = sig, time.Now()
}

func brPost(apiToken string, results []brResult) bool {
	if results == nil {
		results = []brResult{} // "[]", not null
	}
	_, code, err := post(base()+"/api/agents/br-block-results", apiToken, map[string]any{"results": results})
	if err != nil || code != 200 {
		fmt.Fprintf(os.Stderr, "Browser block: results not sent (%d %v), retrying next poll\n", code, err)
		return false
	}
	return true
}
