/**
 * Data files: CSV and Excel with a header block (title, filters, generated at, total), built from
 * plain tables. Pure except for the lazy `xlsx` import. Self-check: files.selfcheck.mjs
 */
export type Cell = string | number | Date | null;
export type DataTable = {
  /** Sheet / file title: "Findings by severity". */
  title: string;
  /** Header block lines under the title: [['Filters', 'Severity: Critical'], ['Total', '58']]. */
  meta: [string, string][];
  headers: string[];
  rows: Cell[][];
  /** Shown instead of rows when there are none. */
  empty?: string;
};

export const NO_RECORDS = 'No records for these filters';

/** caiva-<page>-<tile>-<yyyy-mm-dd-hhmm>.<ext> */
export function fileName(page: string, tile: string, ext: string, at = new Date()): string {
  const slug = (s: string) => s.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48) || 'view';
  const p = (n: number) => String(n).padStart(2, '0');
  const stamp = `${at.getFullYear()}-${p(at.getMonth() + 1)}-${p(at.getDate())}-${p(at.getHours())}${p(at.getMinutes())}`;
  return `caiva-${slug(page)}-${slug(tile)}-${stamp}.${ext}`;
}
export const stampText = (at = new Date()) => at.toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });

// Excel-safe CSV cell: quoted, and a leading = + - @ (formula injection) is defused with an apostrophe.
const csvCell = (v: Cell) => {
  const s = v == null ? '' : v instanceof Date ? v.toISOString() : String(v);
  return `"${(typeof v === 'string' && /^[=+\-@\t\r]/.test(s) ? `'${s}` : s).replace(/"/g, '""')}"`;
};
export function tableToCsv(t: DataTable): string {
  const lines: Cell[][] = [[t.title], ...t.meta.map(([k, v]) => [k, v] as Cell[]), [], t.headers, ...(t.rows.length ? t.rows : [[t.empty ?? NO_RECORDS]])];
  return lines.map((r) => r.map(csvCell).join(',')).join('\r\n');
}

const NUM = /^-?(?:0|[1-9]\d{0,14})(?:\.\d+)?$/;
const ISO = /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/;
/**
 * Typed columns: a column whose every filled cell is a number becomes numeric, every filled cell an
 * ISO date becomes a date; anything mixed stays text (so "007" or "CVE-2024-1" are never mangled).
 */
export function typeColumns(rows: Cell[][], width: number): Cell[][] {
  const kind = Array.from({ length: width }, (_, c) => {
    const vals = rows.map((r) => r[c]).filter((v) => v != null && v !== '');
    if (!vals.length) return 'text';
    if (vals.every((v) => typeof v === 'number' || (typeof v === 'string' && NUM.test(v)))) return 'num';
    if (vals.every((v) => v instanceof Date || (typeof v === 'string' && ISO.test(v)))) return 'date';
    return 'text';
  });
  return rows.map((r) => r.map((v, c) => {
    if (v == null || v === '') return null;
    if (kind[c] === 'num') return Number(v);
    if (kind[c] === 'date') return v instanceof Date ? v : new Date(/[T ]/.test(v as string) && !/(Z|[+-]\d{2}:?\d{2})$/.test(v as string) ? `${v}Z` : (v as string));
    return v;
  }));
}

const sheetName = (s: string, used: Set<string>) => {
  const base = s.replace(/[\\/?*[\]:]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 28) || 'Sheet';
  let name = base;
  for (let i = 2; used.has(name.toLowerCase()); i++) name = `${base.slice(0, 25)} ${i}`;
  used.add(name.toLowerCase());
  return name;
};

/** One workbook, one sheet per table: header block, typed columns, frozen header row, auto width, filter. */
export async function tablesToXlsx(tables: DataTable[]): Promise<Blob> {
  // the bundler resolves the ES build (named exports); plain Node resolves the CommonJS build (under `default`)
  const mod = await import('xlsx');
  const XLSX: typeof mod = mod.CFB ? mod : (mod as unknown as { default: typeof mod }).default;
  const wb = XLSX.utils.book_new();
  const used = new Set<string>();
  const splits: number[] = [];
  for (const t of tables) {
    const head: Cell[][] = [[t.title], ...t.meta.map(([k, v]) => [k, v] as Cell[]), []];
    const body = t.rows.length ? typeColumns(t.rows, t.headers.length) : [[t.empty ?? NO_RECORDS]];
    const ws = XLSX.utils.aoa_to_sheet([...head, t.headers, ...body], { cellDates: true });
    const at = head.length;   // 0-based index of the header row
    ws['!cols'] = t.headers.map((h, c) => ({ wch: Math.min(60, Math.max(8, h.length + 2, ...body.slice(0, 400).map((r) => (r[c] instanceof Date ? 17 : String(r[c] ?? '').length + 1)))) }));
    if (t.rows.length) ws['!autofilter'] = { ref: XLSX.utils.encode_range({ s: { r: at, c: 0 }, e: { r: at + body.length, c: t.headers.length - 1 } }) };
    XLSX.utils.book_append_sheet(wb, ws, sheetName(t.title, used));
    splits.push(at + 1);
  }
  const raw = XLSX.write(wb, { bookType: 'xlsx', type: 'array', compression: true }) as ArrayBuffer;
  // The community build of xlsx cannot write frozen panes, so the sheet XML is patched inside the zip.
  let out: Uint8Array = new Uint8Array(raw);
  try {
    const zip = XLSX.CFB.read(out, { type: 'array' });
    splits.forEach((rowsAbove, i) => {
      const f = XLSX.CFB.find(zip, `/xl/worksheets/sheet${i + 1}.xml`);
      if (!f) return;
      const xml = new TextDecoder().decode(new Uint8Array(f.content as ArrayLike<number>))
        .replace(/<sheetView ([^>]*?)\/>/, `<sheetView $1><pane ySplit="${rowsAbove}" topLeftCell="A${rowsAbove + 1}" activePane="bottomLeft" state="frozen"/></sheetView>`);
      const bytes = new TextEncoder().encode(xml);
      (f as { content: unknown; size: number }).content = bytes;
      f.size = bytes.length;
    });
    out = new Uint8Array(XLSX.CFB.write(zip, { fileType: 'zip', type: 'array', compression: true }) as ArrayLike<number>);
  } catch { /* keep the unpatched workbook: still valid, only without the frozen header */ }
  return new Blob([out as BlobPart], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
}

/**
 * A PDF made of full-page pictures (JPEG). ~40 lines instead of a library: catalog, page tree, and per
 * page one content stream that paints one image over the whole sheet.
 */
export function imagesToPdf(pages: { jpeg: Uint8Array; w: number; h: number; pt: [number, number] }[], title: string): Blob {
  const enc = new TextEncoder();
  const chunks: Uint8Array[] = [];
  const offsets: number[] = [];
  let at = 0;
  const put = (b: Uint8Array | string) => { const u = typeof b === 'string' ? enc.encode(b) : b; chunks.push(u); at += u.length; };
  const obj = (n: number, body: string, stream?: Uint8Array) => {
    offsets[n] = at;
    put(`${n} 0 obj\n${body}\n`);
    if (stream) { put('stream\n'); put(stream); put('\nendstream\n'); }
    put('endobj\n');
  };
  const esc = (s: string) => s.replace(/[^\x20-\x7E]/g, '?').replace(/[\\()]/g, (c) => `\\${c}`);
  put('%PDF-1.4\n%\xE2\xE3\xCF\xD3\n');
  const N = pages.length;
  obj(1, '<< /Type /Catalog /Pages 2 0 R >>');
  obj(2, `<< /Type /Pages /Count ${N} /Kids [${pages.map((_, i) => `${4 + i * 3} 0 R`).join(' ')}] >>`);
  obj(3, `<< /Title (${esc(title)}) /Producer (CAIVA) /CreationDate (D:${new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)}Z) >>`);
  pages.forEach((p, i) => {
    const base = 4 + i * 3;
    const [pw, ph] = p.pt;
    const draw = enc.encode(`q ${pw} 0 0 ${ph} 0 0 cm /Im0 Do Q`);
    obj(base, `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${pw} ${ph}] /Resources << /XObject << /Im0 ${base + 2} 0 R >> >> /Contents ${base + 1} 0 R >>`);
    obj(base + 1, `<< /Length ${draw.length} >>`, draw);
    obj(base + 2, `<< /Type /XObject /Subtype /Image /Width ${p.w} /Height ${p.h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${p.jpeg.length} >>`, p.jpeg);
  });
  const total = 4 + N * 3;
  const xref = at;
  put(`xref\n0 ${total}\n0000000000 65535 f \n${Array.from({ length: total - 1 }, (_, i) => `${String(offsets[i + 1]).padStart(10, '0')} 00000 n \n`).join('')}`);
  put(`trailer\n<< /Size ${total} /Root 1 0 R /Info 3 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
  return new Blob(chunks as BlobPart[], { type: 'application/pdf' });
}
