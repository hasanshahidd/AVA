// Self-check: any tab active => stay signed in. Run: node scripts/idleShared.selfcheck.mjs
import assert from "node:assert/strict";

const { idleMsLeft, latestActivity } = await import(new URL("../src/lib/idleShared.ts", import.meta.url).href);
const MIN = 60_000, IDLE = 30 * MIN, now = 100 * MIN;

// this tab idle 40 min, another tab active 1 min ago: the shared time wins, 29 min left
assert.equal(idleMsLeft(latestActivity(now - 40 * MIN, String(now - MIN)), now, IDLE), 29 * MIN);
// every tab idle past the window: sign out (0 left)
assert.equal(idleMsLeft(latestActivity(now - 40 * MIN, String(now - 35 * MIN)), now, IDLE), 0);
// this tab is the newest: an older shared value does not shorten it
assert.equal(latestActivity(now - MIN, String(now - 20 * MIN)), now - MIN);
// no / bad shared value: this tab's own time
assert.equal(latestActivity(now - 5 * MIN, null), now - 5 * MIN);
assert.equal(latestActivity(now - 5 * MIN, "garbage"), now - 5 * MIN);
console.log("idleShared self-check ok");
