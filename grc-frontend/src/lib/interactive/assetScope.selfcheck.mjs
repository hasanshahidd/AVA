// Self-check for the asset basis rule. Run: node src/lib/interactive/assetScope.selfcheck.mjs  (Node >= 22.18 strips TS types)
import assert from 'node:assert/strict';
import { startsFromAllRows } from './assetScope.ts';

// default basis = managed hosts
assert.equal(startsFromAllRows({}), false);
assert.equal(startsFromAllRows({ scope: '' }), false);
assert.equal(startsFromAllRows({ scope: 'all' }), true);
// naming assets widens (a named sweep-only host must be findable)
assert.equal(startsFromAllRows({ id: '304' }), true);
assert.equal(startsFromAllRows({ id: '301,302' }), true);
assert.equal(startsFromAllRows({ id: '304,!290' }), true);
// EXCLUDING assets does not widen: "not scanned" = managed hosts minus the scanned ones (239, not 241)
assert.equal(startsFromAllRows({ id: '!301,!302,!303,!304' }), false);
assert.equal(startsFromAllRows({ scope: '', id: '!301' }), false);
assert.equal(startsFromAllRows({ scope: 'all', id: '!301' }), true);   // an explicit scope still wins
assert.equal(startsFromAllRows({ id: '!' }), false);
assert.equal(startsFromAllRows({ id: '' }), false);
// asking for uncredentialed hosts widens; excluding them does not
assert.equal(startsFromAllRows({ scan_mode: 'uncredential' }), true);
assert.equal(startsFromAllRows({ scan_mode: 'easm,uncredential' }), true);
assert.equal(startsFromAllRows({ scan_mode: '!uncredential' }), false);
assert.equal(startsFromAllRows({ scan_mode: 'credential' }), false);
console.log('assetScope self-check OK');
