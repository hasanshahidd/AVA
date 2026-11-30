// Self-check for the pure export helpers. Run: node src/lib/interactive/export/files.selfcheck.mjs  (Node >= 22.18 strips TS types)
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { NO_RECORDS, fileName, imagesToPdf, tableToCsv, tablesToXlsx, typeColumns } from './files.ts';

// file names: caiva-<page>-<tile>-<yyyy-mm-dd-hhmm>.<ext>
assert.equal(fileName('dashboard', 'Findings by severity', 'png', new Date(2026, 10, 28, 9, 5)), 'caiva-dashboard-findings-by-severity-2026-11-28-0905.png');
assert.equal(fileName('', '···', 'csv', new Date(2026, 0, 2, 23, 59)), 'caiva-view-view-2026-01-02-2359.csv');

// CSV: header block, blank line, columns, rows; formula injection defused; quotes doubled
const t = { title: 'Open findings', meta: [['Filters', 'Severity: Critical'], ['Total', '2 findings']], headers: ['Finding', 'CVSS'], rows: [['=cmd|x', '9.8'], ['He said "hi"', '']] };
const csv = tableToCsv(t).split('\r\n');
assert.equal(csv[0], '"Open findings"');
assert.equal(csv[1], '"Filters","Severity: Critical"');
assert.equal(csv[3], '');
assert.equal(csv[4], '"Finding","CVSS"');
assert.equal(csv[5], `"'=cmd|x","9.8"`);
assert.equal(csv[6], '"He said ""hi""",""');
assert.equal(csv.length, 7);
// an empty set still says so
assert.ok(tableToCsv({ ...t, rows: [] }).endsWith(`"${NO_RECORDS}"`));

// typed columns: all-numeric -> numbers, all-ISO -> dates, mixed / leading zeros / ids stay text
const typed = typeColumns([['7', '2026-11-01', '007', 'CVE-2024-1'], ['9.8', '2026-11-02T10:00:00', '12', ''], ['', '', '', 'x']], 4);
assert.equal(typed[0][0], 7); assert.equal(typed[1][0], 9.8); assert.equal(typed[2][0], null);
assert.ok(typed[0][1] instanceof Date && typed[1][1] instanceof Date);
assert.equal(typed[0][2], '007'); assert.equal(typed[1][2], '12');
assert.equal(typed[0][3], 'CVE-2024-1');

// workbook: one sheet per table, unique sheet names, frozen header row, every row present
const XLSX = createRequire(import.meta.url)('xlsx');
const rows = Array.from({ length: 1200 }, (_, i) => [`Finding ${i}`, String(i % 10)]);
const blob = await tablesToXlsx([{ ...t, rows }, { ...t, rows: [] }, { ...t, title: 'Open findings' }]);
const buf = Buffer.from(await blob.arrayBuffer());
const wb = XLSX.read(buf, { type: 'buffer' });
assert.deepEqual(wb.SheetNames, ['Open findings', 'Open findings 2', 'Open findings 3']);
const aoa = XLSX.utils.sheet_to_json(wb.Sheets['Open findings'], { header: 1 });
assert.equal(aoa.length, 3 + 1 + 1 + 1200);                 // title + 2 meta, blank, header, rows
assert.equal(aoa[4][0], 'Finding'); assert.equal(aoa[5][1], 0);   // CVSS column became numeric
assert.equal(XLSX.utils.sheet_to_json(wb.Sheets['Open findings 2'], { header: 1 }).pop()[0], NO_RECORDS);
const zip = XLSX.CFB.read(buf, { type: 'buffer' });
const xml = Buffer.from(XLSX.CFB.find(zip, '/xl/worksheets/sheet1.xml').content).toString('utf8');
assert.match(xml, /<pane ySplit="5" topLeftCell="A6" activePane="bottomLeft" state="frozen"\/>/);

// PDF: header, one page object + content + image per page, xref offsets point at "n 0 obj"
const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]);
const pdf = Buffer.from(await imagesToPdf([{ jpeg, w: 10, h: 5, pt: [842, 595] }, { jpeg, w: 10, h: 5, pt: [842, 595] }], 'T (x)').arrayBuffer());
const txt = pdf.toString('latin1');
assert.ok(txt.startsWith('%PDF-1.4'));
assert.match(txt, /\/Count 2 \/Kids \[4 0 R 7 0 R\]/);
assert.match(txt, /\/Title \(T \\\(x\\\)\)/);
const xref = Number(/startxref\n(\d+)/.exec(txt)[1]);
assert.ok(txt.slice(xref).startsWith('xref\n0 10\n'));
txt.slice(xref).split('\n').slice(3, 12).forEach((line, i) => assert.ok(txt.slice(Number(line.slice(0, 10))).startsWith(`${i + 1} 0 obj`), `xref entry ${i + 1}`));

console.log('files.selfcheck: ok');
