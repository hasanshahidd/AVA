// CSV export for Help Desk lists. Same escaping as the asset change-history export
// (assets/[id]/_components/change-history/ChangeHistory.tsx csvOf/download), which
// isn't importable here without pulling that whole component + its stylesheet.

/** Text a spreadsheet could run as a formula: a leading = + - @ (or tab/CR). A plain number
 *  ("-500", "+3.5") is a value, not a formula, and is left alone. */
export const formulaLike = (s: string): boolean =>
  /^\s*[=+\-@]|^[\t\r]/.test(s) && !/^\s*[+-]?\d+(\.\d+)?\s*$/.test(s);

/** A number as a file carries it: arithmetic noise dropped (88.90000000000001 -> 88.9). */
export const cleanNumber = (n: number): number =>
  Number.isInteger(n) || !Number.isFinite(n) ? n : Number(n.toPrecision(12));

/** Quote every cell; formula-like text gets an apostrophe so a spreadsheet never runs it. */
export function csvCell(v: unknown): string {
  const s = typeof v === "number" ? String(cleanNumber(v)) : String(v ?? "");
  return `"${(formulaLike(s) ? `'${s}` : s).replace(/"/g, '""')}"`;
}

export function toCsv(head: string[], rows: unknown[][]): string {
  return [head, ...rows].map((r) => r.map(csvCell).join(",")).join("\r\n");
}

export function downloadCsv(filename: string, text: string) {
  // BOM so Excel opens UTF-8 (names, em dashes) correctly
  const url = URL.createObjectURL(new Blob(["﻿", text], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}


/** Same rows as an .xlsx workbook (one sheet). SheetJS is already a dependency; it is loaded
 *  only when someone exports. Cells are written as values, never formulas, and text that
 *  starts with = + - @ gets the same apostrophe guard as the CSV. */
export async function downloadXlsx(filename: string, head: string[], rows: unknown[][], sheet = "Export") {
  const XLSX = await import("xlsx");
  const safe = (v: unknown) => {
    if (v === null || v === undefined) return "";
    if (typeof v === "number") return cleanNumber(v);
    if (typeof v === "boolean") return v;
    const s = String(v);
    return formulaLike(s) ? `'${s}` : s;
  };
  const ws = XLSX.utils.aoa_to_sheet([head, ...rows.map((r) => r.map(safe))]);
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, ws, sheet.slice(0, 31));
  XLSX.writeFile(wb, filename);
}
