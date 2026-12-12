// Run: node --test "src/app/(dashboard)/assets/[id]/_patches-model.check.ts" (Node 22+; *.check.ts is outside tsconfig)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { windowsPatchRows, isFullPatchList, linuxPendingRows, catalogUrl, patchDate } from './_patches-model.ts';

test('every installed patch is one row, newest first, from the full list, the latest-8 list and the agent KBs', () => {
  const wu = {
    hotfix_count: 4,
    recent_hotfixes: [{ id: 'KB3', type: 'Security Update', installed: '12/09/2026 00:00:00' }],
    installed_hotfixes: [
      { id: 'KB3', type: 'Security Update', installed: '12/09/2026 00:00:00' },
      { id: 'KB1', type: 'Update', installed: '11/01/2026 00:00:00' },
    ],
  };
  const rows = windowsPatchRows(wu, ['KB1', 'KB9']);
  assert.deepEqual(rows, [
    { id: 'KB3', type: 'Security Update', installed: '2026-12-09' },
    { id: 'KB1', type: 'Update', installed: '2026-11-01' },
    { id: 'KB9', type: '', installed: '' },
  ]);
  assert.equal(isFullPatchList(wu, rows), true);
});

test('an older scan with only the latest patches says so', () => {
  const wu = { hotfix_count: 12, recent_hotfixes: [{ id: 'KB2', installed: '12/01/2026' }] };
  const rows = windowsPatchRows(wu);
  assert.equal(rows.length, 1);
  assert.equal(isFullPatchList(wu, rows), false);
  assert.deepEqual(windowsPatchRows(undefined), []);
});

test('pending Linux security updates become rows; nothing named is no rows', () => {
  assert.deepEqual(linuxPendingRows({ pending_packages: [
    { name: 'libssl3', installed: '3.0.2-1', available: '3.0.2-2', source: 'Ubuntu:22.04/jammy-security' },
    { name: 'openssl-1:3.0.7', advisory: 'RHSA-2024:1234', severity: 'Important' }, { name: '' }] }), [
    { name: 'libssl3', installed: '3.0.2-1', available: '3.0.2-2', from: 'Ubuntu:22.04/jammy-security', severity: '' },
    { name: 'openssl-1:3.0.7', installed: '', available: '', from: 'RHSA-2024:1234', severity: 'Important' },
  ]);
  assert.deepEqual(linuxPendingRows({ pending_security_updates: 3 }), []);
});

test('KB links go to the Microsoft Update Catalog; dates read year first', () => {
  assert.equal(catalogUrl('KB5135566'), 'https://www.catalog.update.microsoft.com/Search.aspx?q=KB5135566');
  assert.equal(patchDate('12/09/2026 00:00:00'), '2026-12-09');
  assert.equal(patchDate(null), '');
});
