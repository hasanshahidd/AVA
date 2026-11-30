// Self-check for the pure filter helpers. Run: node src/lib/interactive/filters.selfcheck.mjs  (Node >= 22.18 strips TS types)
import assert from 'node:assert/strict';
import { clean, dec, enc, encodeStack, encodeTarget, exclude, merge, parseStack, parseTarget, qs, readNs, selection, toggle, without, writeNs } from './filters.ts';

assert.equal(enc.list(['critical', 'high']), 'critical,high');
assert.deepEqual(dec.list(enc.list(['a,b', 'c'])), ['a,b', 'c']);
assert.deepEqual(dec.include('critical,!info'), ['critical']);
assert.deepEqual(dec.exclude('critical,!info,!'), ['info']);
assert.deepEqual(dec.range('8..30'), { min: 8, max: 30 });
assert.deepEqual(dec.range('..7'), { min: undefined, max: 7 });
assert.deepEqual(dec.range('0.1..'), { min: 0.1, max: undefined });
assert.equal(dec.range('critical'), null);
assert.equal(dec.bool('1'), true); assert.equal(dec.bool('0'), false); assert.equal(dec.bool(undefined), null);
assert.equal(enc.range(91, null), '91..');

assert.deepEqual(clean({ b: '1', a: '', c: 'x' }), { b: '1', c: 'x' });
assert.deepEqual(Object.keys(clean({ b: '1', a: '2' })), ['a', 'b']);
assert.deepEqual(merge({ severity: 'critical', kev: '1' }, { severity: 'high' }), { kev: '1', severity: 'high' });
assert.deepEqual(without({ a: '1', b: '2' }, ['a']), { b: '2' });

// toggle: enum keys multi-select, others set/unset
let f = toggle({}, { severity: 'critical' }, ['severity']);
assert.deepEqual(f, { severity: 'critical' });
f = toggle(f, { severity: 'high' }, ['severity']);
assert.deepEqual(f, { severity: 'critical,high' });
f = toggle(f, { severity: 'critical' }, ['severity']);
assert.deepEqual(f, { severity: 'high' });
assert.deepEqual(toggle(f, { severity: 'high' }, ['severity']), {});
assert.deepEqual(toggle({}, { age: '8..30' }), { age: '8..30' });
assert.deepEqual(toggle({ age: '8..30' }, { age: '31..90' }), { age: '31..90' });
assert.deepEqual(toggle({ age: '8..30' }, { age: '8..30' }), {});
// a two-key datum (grid cell) goes on and off as one
f = toggle({}, { severity: 'critical', age: '8..30' }, ['severity']);
assert.deepEqual(f, { age: '8..30', severity: 'critical' });
assert.deepEqual(toggle(f, { severity: 'critical', age: '8..30' }, ['severity']), {});

assert.deepEqual(exclude({ severity: 'info' }, 'severity', 'info'), { severity: '!info' });
assert.deepEqual(exclude({}, 'kev', '1', true), { kev: '0' });

assert.equal(selection({}, { severity: 'critical' }, ['severity']), null);
assert.equal(selection({ severity: 'critical,high' }, { severity: 'high' }, ['severity']), 'selected');
assert.equal(selection({ severity: 'critical' }, { severity: 'high' }, ['severity']), 'dimmed');
assert.equal(selection({ severity: '!info' }, { severity: 'high' }, ['severity']), null);
assert.equal(selection({ severity: '!info' }, { severity: 'info' }, ['severity']), 'dimmed');
assert.equal(selection({ severity: 'critical' }, { severity: 'critical', age: '8..30' }, ['severity']), null);
assert.equal(selection({ severity: 'critical', age: '8..30' }, { severity: 'critical', age: '8..30' }, ['severity']), 'selected');
assert.equal(selection({ severity: 'high' }, { severity: 'critical', age: '8..30' }, ['severity']), 'dimmed');

const t = { entity: 'findings', filters: { severity: 'critical', age: '8..30' } };
assert.equal(encodeTarget(t), 'findings:age=8..30;severity=critical');
assert.deepEqual(parseTarget(encodeTarget(t)), { entity: 'findings', filters: { age: '8..30', severity: 'critical' } });
const odd = { entity: 'assets', filters: { q: 'a;b|c~d:e=f, g', sev: '!x,y' }, title: 'Top | assets ~ now; ok' };
assert.deepEqual(parseTarget(encodeTarget(odd)), odd);
assert.deepEqual(parseStack(encodeStack([t, odd])), [{ ...t, filters: clean(t.filters) }, odd]);
assert.deepEqual(parseStack('nonsense|findings:'), [{ entity: 'findings', filters: {} }]);
assert.equal(parseTarget('1bad:x=1'), null);

const p = new URLSearchParams('tab=x&pf.severity=critical&pf.age=8..30&f.kev=1');
assert.deepEqual(readNs(p, 'pf'), { age: '8..30', severity: 'critical' });
writeNs(p, 'pf', { severity: 'critical,!info' });
assert.equal(qs(p), '?tab=x&f.kev=1&pf.severity=critical,!info');
assert.deepEqual(readNs(new URLSearchParams(qs(p)), 'pf'), { severity: 'critical,!info' });
// the drill stack survives a real query-string round trip
const u = new URLSearchParams(); u.set('drill', encodeStack([t, odd]));
assert.deepEqual(parseStack(new URLSearchParams(qs(u)).get('drill')), [{ ...t, filters: clean(t.filters) }, odd]);
// agent A: a datum may carry several values of an enum key
{
  const two = toggle({}, { severity: 'critical,high' }, ['severity']);
  assert.deepEqual(two, { severity: 'critical,high' });
  assert.deepEqual(selection(two, { severity: 'critical,high' }, ['severity']), 'selected');
  assert.deepEqual(selection(two, { severity: 'high' }, ['severity']), 'selected');
  assert.deepEqual(toggle(two, { severity: 'critical,high' }, ['severity']), {});
  assert.deepEqual(toggle({ severity: 'critical' }, { severity: 'critical,high' }, ['severity']), { severity: 'critical,high' });
}
console.log('filters self-check OK');
