// Self-check for the plain-language search filters. Run: node src/lib/interactive/searchFilters.selfcheck.mjs
import assert from 'node:assert/strict';
import { carry, fromTree, qualifiers, registerFilters, valueWords, withFilter, leftOut } from './searchFilters.ts';

const F = (key, field, kind, home, reach, extra = {}) => ({ key, field, label: key, kind, prefix: '', home, counts: home, options: [], applies: Object.keys(reach), reach, ...extra });
const cat = {
  types: [{ key: 'assets', name: 'Assets' }, { key: 'findings', name: 'Vulnerabilities' }, { key: 'hosts', name: 'Hosts' }],
  filters: [
    F('sev', 'sev', 'multi', 'findings', { findings: 'own', assets: 'findings' }),
    F('finding_status', 'status', 'single', 'findings', { findings: 'own', assets: 'findings' }, { prefix: 'is:any' }),
    F('dept', 'dept', 'single', 'assets', { assets: 'own', findings: 'assets', hosts: 'assets' }),
    F('kev', 'kev', 'bool', 'findings', { findings: 'own', assets: 'findings' }),
    F('age', 'age', 'days', 'findings', { findings: 'own', assets: 'findings' }),
  ],
};
const picks = { sev: 'critical,high', finding_status: 'in_progress', dept: 'Finance "A"', kev: 'yes', age: '0..30' };
assert.equal(qualifiers(picks, cat), 'sev:critical,high is:any finding_status="in_progress" dept="Finance \\"A\\"" kev:yes age>=0 age<=30');
assert.equal(qualifiers({ age: '91..' }, cat), 'age>=91');
assert.equal(valueWords(cat.filters[4], '0..30'), 'Last 30 days');
assert.deepEqual(leftOut(cat.filters[0], cat, []).map((t) => t.key), ['hosts']);          // severity cannot reach hosts

// picks -> tree -> picks, for a type that owns some filters and reaches the others through a relation
for (const entity of ['findings', 'assets']) {
  let tree = { entity, where: [], q: 'web', relations: [] };
  for (const d of cat.filters) tree = withFilter(tree, d, picks[d.key]);
  assert.deepEqual(fromTree(tree, cat), picks, entity);
  for (const d of cat.filters) tree = withFilter(tree, d, '');
  assert.deepEqual(tree, { entity, where: [], q: 'web', relations: [] }, `${entity} cleared`);
}
const onAssets = withFilter({ entity: 'assets', where: [], q: '', relations: [] }, cat.filters[1], 'open');
assert.deepEqual(onAssets.relations, [{ rel: 'findings', mode: 'have', q: '', relations: [], where: [{ field: 'is', op: 'eq', value: 'any', not: false }, { field: 'status', op: 'eq', value: 'open', not: false }] }]);
assert.equal(withFilter({ entity: 'hosts', where: [], q: '', relations: [] }, cat.filters[0], 'critical'), null);

// a register bar's filters <-> global picks; what has no equivalent is named, never dropped silently
assert.deepEqual(carry('findings', { severity: 'critical,high', kev: '1', source: 'nessus' }, (k) => k), { f: { sev: 'critical,high', kev: 'yes' }, dropped: ['source'] });
assert.deepEqual(carry(undefined, { status: 'Up' }, () => 'Status'), { f: {}, dropped: ['Status'] });
assert.deepEqual(registerFilters('assets', { crit: 'high', dept: 'Finance', sev: 'critical' }, cat), { filters: { criticality: 'high', department: 'finance' }, dropped: ['sev'] });
assert.deepEqual(registerFilters('riskAssets', { exposed: 'yes', crit: 'High', dept: 'Finance', os: 'x' }, cat), { filters: { side: 'external', criticality: 'high', department: 'finance' }, dropped: ['os'] });
assert.deepEqual(carry('riskAssets', { side: 'internal', band: 'severe' }, (k) => k), { f: { exposed: 'no' }, dropped: ['band'] });
console.log('searchFilters self-check passed');
