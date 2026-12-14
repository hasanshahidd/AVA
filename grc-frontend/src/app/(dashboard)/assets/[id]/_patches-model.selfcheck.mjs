// Self-check for the patch-list helpers. Run: node "src/app/(dashboard)/assets/[id]/_patches-model.selfcheck.mjs"  (Node >= 22.18 strips TS types)
import assert from 'node:assert/strict';
import { updateKind, updateHistoryRows, windowsPatchRows } from './_patches-model.ts';

// shapes exactly as the deep probe's update_history section reports them (captured on HP-PC)
const uh = {
  packages: { KB5143579: 'RollupFix', KB5137299: 'DotNetRollup_481', KB5135000: 'KB5135000' },
  history: [
    { kb: 'KB5137282', title: '2026-12 .NET Framework Security Update (KB5137282)', date: '2026-12-11', op: 1, result: 2, url: '' },
    { kb: 'KB5137282', title: '2026-12 .NET Framework Security Update (KB5137282)', date: '2026-12-11', op: 1, result: 4, url: '' },
    { kb: '', title: '9NRZT3Q9R3DL-Microsoft.WindowsAppRuntime.2', date: '2026-12-13', op: 1, result: 2, url: '' },
    { kb: '', title: '9NRZT3Q9R3DL-Microsoft.WindowsAppRuntime.2', date: '2026-12-13', op: 1, result: 2, url: '' },
    { kb: 'KB5135000', title: '2026-11 Critical Update (KB5135000)', date: '2026-12-03', op: 1, result: 2, url: '' },
    { kb: 'KB2267602', title: 'Security Intelligence Update for Microsoft Defender Antivirus - KB2267602 (Version 1.465.72.0)', date: '2026-12-13', op: 1, result: 2, url: '' },
  ],
};
const wu = { installed_hotfixes: [
  { id: 'KB5143579', type: 'Security Update', installed: '12/11/2026 00:00:00' },
  { id: 'KB5135000', type: 'Update', installed: '12/03/2026 00:00:00' },
  { id: 'KB5135565', type: 'Security Update', installed: '12/11/2026 00:00:00' },
  { id: 'KB5137282', type: 'Security Update', installed: '12/11/2026 00:00:00' },
] };

const rows = windowsPatchRows(wu, undefined, uh);
const by = Object.fromEntries(rows.map((r) => [r.id, r]));
assert.equal(by.KB5135000.name, '2026-11 Critical Update (KB5135000)');          // Windows names what Microsoft doesn't publish
assert.equal(by.KB5135000.kind, 'Critical update');
assert.equal(by.KB5143579.name, ''); assert.equal(by.KB5143579.kind, 'Cumulative update');   // component store says what it is
assert.equal(by.KB5135565.name, ''); assert.equal(by.KB5135565.kind, '');        // nothing knows it: stays honest-empty
assert.equal(by.KB5137282.failed, 1); assert.equal(by.KB5137282.kind, '.NET');   // one failed attempt, then installed
assert.deepEqual(windowsPatchRows(wu).map((r) => r.id), rows.map((r) => r.id));  // no history: same list as before

const hist = updateHistoryRows(uh);
assert.equal(hist.length, 5);                                                     // the two identical Store rows fold into one
assert.equal(hist.find((h) => h.kind === 'Store app').times, 2);
assert.equal(hist.filter((h) => !h.ok).length, 1);
assert.equal(hist.find((h) => !h.ok).result, 'Failed');
assert.equal(updateKind('Windows Malicious Software Removal Tool x64 - v5.148 (KB890830)'), 'Malware removal tool');
assert.equal(updateHistoryRows(null).length, 0);
assert.equal(updateKind('Areca Technology Corporation - System - 6.20.0.41'), 'Driver');
assert.equal(updateKind('2026-12 .NET Framework Security Update (KB5137282)'), '.NET');
console.log('patches-model selfcheck ok');
