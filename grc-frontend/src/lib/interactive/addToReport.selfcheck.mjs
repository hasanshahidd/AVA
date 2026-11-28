// node --experimental-strip-types src/lib/interactive/addToReport.selfcheck.mjs
import assert from 'node:assert/strict';
import { reportSpecFor } from './addToReport.ts';
const now = new Date('2026-11-28T12:00:00Z');
let s = reportSpecFor('findings', { severity: 'critical', age: '8..30', kev: '1' }, now);
assert.equal(s.dataset, 'vulnerabilities');
assert.deepEqual(s.filters, [
  { col: 'severity', op: 'eq', value: 'critical' },
  { col: 'discovered_at', op: 'before', value: '2026-11-21' }, { col: 'discovered_at', op: 'after', value: '2026-10-28' },
  { col: 'kev_flag', op: 'eq', value: 'true' },
]);
assert.deepEqual(s.unsupported, []);
s = reportSpecFor('findings', { severity: 'critical,high', internet_facing: '1', asset: '304' }, now);
assert.deepEqual(s.unsupported, ['severity=critical,high', 'internet_facing=1']);
assert.deepEqual(s.asset_ids, [304]);
s = reportSpecFor('assets', { id: '290,304,296', criticality: 'high' }, now);
assert.deepEqual([s.dataset, s.asset_ids, s.filters], ['assets', [290, 304, 296], [{ col: 'criticality', op: 'eq', value: 'high' }]]);
assert.equal(reportSpecFor('advisories', {}, now), null);
console.log('addToReport selfcheck ok');
