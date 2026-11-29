"use client";

/** "CSV" + "Excel" download buttons for a Help Desk list. The caller passes the rows it is
 *  SHOWING (its search and filters applied, from an API that already enforces the user's
 *  permissions), so a file never holds more than the screen. Private file: not a route. */
import { useState } from "react";
import { Download, FileSpreadsheet } from "lucide-react";
import { Btn } from "./_admin";
import { downloadCsv, downloadXlsx, toCsv } from "./_csv";

export type ExportCol<T> = [header: string, value: (row: T) => unknown];

export function ExportButtons<T>({ name, cols, rows }: { name: string; cols: ExportCol<T>[]; rows: T[] }) {
  const [busy, setBusy] = useState(false);
  const stem = `${name}-${new Date().toISOString().slice(0, 10)}`;
  const head = cols.map((c) => c[0]);
  const body = () => rows.map((r) => cols.map((c) => c[1](r)));
  const xlsx = async () => {
    setBusy(true);
    try { await downloadXlsx(`${stem}.xlsx`, head, body(), name); } finally { setBusy(false); }
  };
  const title = `Download the ${rows.length} row${rows.length === 1 ? "" : "s"} shown`;
  return (
    <>
      <Btn icon={<Download size={14} />} disabled={!rows.length} title={title}
        onClick={() => downloadCsv(`${stem}.csv`, toCsv(head, body()))}>CSV</Btn>
      <Btn icon={<FileSpreadsheet size={14} />} disabled={!rows.length} busy={busy} title={title} onClick={xlsx}>Excel</Btn>
    </>
  );
}
