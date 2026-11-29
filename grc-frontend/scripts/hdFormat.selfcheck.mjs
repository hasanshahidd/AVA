// Self-check for the Help Desk display helpers. Run: node scripts/hdFormat.selfcheck.mjs (Node 22.18+).
import assert from 'node:assert/strict';
import { deltaText, fmtDuration, fmtDurationDays, humanize, impactUrgency, matchVerb, splitByActivity } from '../src/lib/hdFormat.ts';

// Adaptive duration: minutes, hours, days — never "0.0d" for a short average.
assert.equal(fmtDuration(35 / 60), '35m');
assert.equal(fmtDuration(0), '0m');
assert.equal(fmtDuration(0.999), '1.0h', '59.94 minutes rounds to an hour, not "60m"');
assert.equal(fmtDuration(4.6), '4.6h');
assert.equal(fmtDuration(47.9), '47.9h');
assert.equal(fmtDuration(55.2), '2.3d');
assert.equal(fmtDuration(null), '—');
assert.equal(fmtDuration(undefined, 'No replies'), 'No replies');
assert.equal(fmtDuration(Number.NaN), '—');
// Days in (avg_resolution_days): 0.05 d is 1.2 h, the "Avg resolution 0.0d" bug.
assert.equal(fmtDurationDays(0.05), '1.2h');
assert.equal(fmtDurationDays(0.19), '4.6h');
assert.equal(fmtDurationDays(2.3), '2.3d');
assert.equal(fmtDurationDays(null, 'None resolved yet'), 'None resolved yet');

// Change chips: hidden (null) without a previous period; rates in percentage points.
assert.equal(deltaText(null), null);
assert.equal(deltaText(undefined, ' pts'), null);
assert.equal(deltaText(27.3, ' pts'), '27.3 pts');
assert.equal(deltaText(-4, ' pts'), '4 pts', 'magnitude only; the arrow shows the direction');
assert.equal(deltaText(12, '%'), '12%');
assert.equal(deltaText(-0.5, ' hrs'), '30m');
assert.equal(deltaText(1.5, ' days'), '36.0h');
assert.equal(deltaText(3, ' days'), '3.0d');
assert.equal(deltaText(0.1, ' days'), '2.4h');
assert.equal(deltaText(0.42, ' stars'), '0.4★');

// Pluralisation of the list's count line.
assert.equal(matchVerb(1), 'matches');
assert.equal(matchVerb(0), 'match');
assert.equal(matchVerb(5), 'match');

// Agents with nothing in the window go behind the toggle; order kept.
const rows = [{ id: 'a', assigned: 3, resolved: 0 }, { id: 'b', assigned: 0, resolved: 0 }, { id: 'c', assigned: 0, resolved: 2 }];
const { active, idle } = splitByActivity(rows);
assert.deepEqual(active.map((r) => r.id), ['a', 'c']);
assert.deepEqual(idle.map((r) => r.id), ['b']);
assert.equal(rows.length, 3, 'input not mutated');

// Stored code words shown to people: one helper, sentence case, acronyms untouched.
assert.equal(humanize('in_use'), 'In use');
assert.equal(humanize('network_sweep'), 'Network sweep');
assert.equal(humanize('preventive maintenance'), 'Preventive maintenance');
assert.equal(humanize('P1 – Critical'), 'P1 – Critical');
assert.equal(humanize('VPN'), 'VPN');
assert.equal(humanize(null), '');
assert.equal(impactUrgency('medium', 'high'), 'Medium impact · High urgency');
assert.equal(impactUrgency('low', null), 'Low impact');

console.log('hdFormat.selfcheck OK');
