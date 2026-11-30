// Self-check for the Help Desk display helpers. Run: node scripts/hdFormat.selfcheck.mjs (Node 22.18+).
import assert from 'node:assert/strict';
import { averageOf, baselineText, deltaText, fmtDuration, fmtDurationDays, fmtSeconds, humanValue, humanize, impactUrgency, matchVerb, ofText, percentOf, splitByActivity } from '../src/lib/hdFormat.ts';

// Adaptive duration: minutes, hours, days — never "0.0d" for a short average.
assert.equal(fmtDuration(35 / 60), '35m');
assert.equal(fmtDuration(0), '0m');
assert.equal(fmtDuration(10 / 3600), '<1m', 'a 10-second reply is not "0m"');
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

// Acronyms read as acronyms (QA r10 #11: CMDB dialog "Easm", "Has edr").
assert.equal(humanize('easm'), 'EASM');
assert.equal(humanize('has_edr'), 'Has EDR');
assert.equal(humanize('ephi_environment'), 'ePHI environment');
assert.equal(humanize('windows'), 'Windows');
assert.equal(humanize('none'), 'None');
assert.equal(humanValue('windows'), 'Windows');
assert.equal(humanValue(4), 4);

// Report preview durations read like the file (QA r10 #8: preview "1", file "1s").
assert.equal(fmtSeconds(1), '1s');
assert.equal(fmtSeconds(720), '12m');
assert.equal(fmtSeconds(3600 + 300), '1h 5m');
assert.equal(fmtSeconds(2 * 86400 + 4 * 3600 + 59), '2d 4h');
assert.equal(fmtSeconds('90'), '1m');
assert.equal(fmtSeconds(null), null);
assert.equal(fmtSeconds('n/a'), null);

// The baseline a change chip is measured from, in the KPI's unit (QA r10 #2).
assert.equal(baselineText(0, ' hrs'), '0m');
assert.equal(baselineText(0, ' pts'), '0%');
assert.equal(baselineText(0.0833, ' days'), '2.0h');
assert.equal(baselineText(4.25, ' stars'), '4.3/5');
assert.equal(baselineText(null, ' pts'), null);


// r11 (a): a percentage opens its numerator, and the list names the denominator
assert.deepEqual(percentOf('verdict', 15), { sla: 'met', of: 15, of_what: 'verdict' });
assert.deepEqual(percentOf('fr_target'), { fr_sla: 'within' });
const url = (q) => { const p = new URLSearchParams(q); return (k) => p.get(k); };
assert.equal(ofText(12, url('sla=met&of=15&of_what=verdict')), '12 met of 15 with an SLA verdict');
assert.equal(ofText(12, url('sla=met,breached&of=15&of_what=verdict')), null, 'filter changed since: no claim');
assert.equal(ofText(20, url('sla=met&of=15&of_what=verdict')), null, 'never more met than judged');
assert.equal(ofText(3, url('res_sla=within&of=4&of_what=res_target')), '3 resolved within SLA of 4 with a resolution target');
// r11 (b): an average opens its tickets sorted by that time, longest first
assert.deepEqual(averageOf('response'), { has: 'response', sort: 'first_response' });
assert.deepEqual(averageOf('resolution'), { has: 'resolution', sort: 'resolution' });

console.log('hdFormat.selfcheck OK');
