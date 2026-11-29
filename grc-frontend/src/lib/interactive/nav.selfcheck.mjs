// Self-check for the pure navigation helpers. Run: node src/lib/interactive/nav.selfcheck.mjs
import assert from 'node:assert/strict';
import { drillOf, nextState, pageLabel, safeFrom, stripFrom, withFrom } from './navPure.ts';

// only same-origin paths are accepted as an origin
assert.equal(safeFrom('/assets?tab=overview'), '/assets?tab=overview');
for (const bad of ['//evil.example', 'https://evil.example', 'javascript:alert(1)', '/' + String.fromCharCode(92) + 'evil', '', null, '/a\nb']) assert.equal(safeFrom(bad), null);

assert.equal(stripFrom('/assets/5?tab=hw&from=%2Fassets'), '/assets/5?tab=hw');
assert.equal(withFrom('/assets/5', '/assets?tab=overview&drill=hosts:a=1'), '/assets/5?from=%2Fassets%3Ftab%3Doverview%26drill%3Dhosts%3Aa%3D1');
assert.equal(withFrom('/assets/5?from=%2Fx', '/y'), '/assets/5?from=%2Fx');          // never overwritten
assert.equal(withFrom('/a', '/b?from=%2Fc'), '/a?from=%2Fb');                        // origins do not nest
assert.equal(withFrom('https://x.example/a', '/b'), 'https://x.example/a');          // external links untouched

// history bookkeeping
const a = nextState('push', null, '/assets?tab=overview', '/assets?tab=overview&drill=x', 'k1');
assert.deepEqual(a, { __navIdx: 1, __navKey: 'k1', __navDepth: 1, __navFrom: undefined, __navPrev: '/assets?tab=overview' });  // same page: drawer open
const b = nextState('push', a, '/assets?tab=overview&drill=x', '/assets/5', 'k2');
assert.deepEqual(b, { __navIdx: 2, __navKey: 'k2', __navDepth: 0, __navFrom: '/assets?tab=overview&drill=x', __navPrev: '/assets?tab=overview&drill=x' });
const c = nextState('push', b, '/assets/5', '/assets/5?tab=hardware', 'k3');
assert.deepEqual(c, { __navIdx: 3, __navKey: 'k3', __navDepth: 1, __navFrom: '/assets?tab=overview&drill=x', __navPrev: '/assets/5' });  // Back link = go(-2)
assert.deepEqual(nextState('replace', c, '/assets/5?tab=hardware', '/assets/5?tab=hardware&q=a', 'k4'), c);
assert.deepEqual(nextState('replace', null, '/x', '/x?a=1', 'k5'), { __navIdx: 0, __navKey: 'k5', __navDepth: 0, __navFrom: undefined, __navPrev: undefined });

assert.equal(pageLabel('/assets?tab=overview&drill=x'), 'Inventory overview');
assert.equal(pageLabel('/assets?tab=inventory'), 'Inventory register');
assert.equal(pageLabel('/vulnerabilities/77'), 'Finding #77');
assert.equal(pageLabel('/vulnerabilities?pane=reg'), 'Vulnerability register');
assert.equal(pageLabel('/something-new'), 'Something new');
assert.equal(drillOf('/dashboard?drill=findings:severity=critical'), 'findings:severity=critical');
console.log('nav selfcheck ok');
