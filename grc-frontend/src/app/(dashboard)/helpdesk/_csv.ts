// CSV export for Help Desk lists. Same escaping as the asset change-history export
// (assets/[id]/_components/change-history/ChangeHistory.tsx csvOf/download), which
// isn't importable here without pulling that whole component + its stylesheet.

/** Quote every cell; a leading = + - @ (or tab/CR) gets an apostrophe so a
 *  spreadsheet never runs it as a formula. */
export function csvCell(v: unknown): string {
  const s = String(v ?? "");
  return `"${(/^\s*[=+\-@]|^[\t\r]/.test(s) ? `'${s}` : s).replace(/"/g, '""')}"`;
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

