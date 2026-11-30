"use client";

/**
 * Shared bits for the Governance sub-pages (_tabs, _risk, _cab, _categories, _org): the write helper,
 * busy/error runners, the loading gate, icon buttons, the matrix grid and empty states.
 * Private file: not a route.
 */
import { useState, type ReactNode } from "react";
import { Plus, type LucideIcon } from "lucide-react";
import { apiClient } from "@/lib/api";
import { ErrorBanner, Loading } from "../../_ui";
import { Btn, Input } from "../../_admin";
import { levelLabel } from "./_gov_order";

export const G = "/helpdesk/admin/governance";

// ── write helper (post/put/patch/delete → {ok,data}|{ok:false,error}) ───────
export type CallRes = { ok: boolean; data?: any; error?: string };

function errText(e: any): string {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d: any) => (typeof d === "string" ? d : d?.msg || "Invalid value")).join("; ");
  }
  return e?.message || "Something went wrong — please try again.";
}

export async function call(method: "post" | "put" | "patch" | "delete", path: string, body?: unknown): Promise<CallRes> {
  try {
    const res = method === "delete" ? await apiClient.delete(path) : await apiClient[method](path, body ?? {});
    return { ok: true, data: res.data };
  } catch (e: any) {
    return { ok: false, error: errText(e) };
  }
}

/** Page-level action runner: tracks the busy key, shows the server error inline, reloads on success. */
export function useAct(reload: () => void) {
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const act = async (key: string, fn: () => Promise<CallRes>): Promise<boolean> => {
    setBusy(key); setErr(null);
    const r = await fn();
    setBusy(null);
    if (r.ok) { reload(); return true; }
    setErr(r.error || "Request failed.");
    return false;
  };
  return { err, busy, act, setErr };
}

/** Modal-level saver: keeps the server error inside the modal and closes on success. */
export function useSave(onSaved: () => void) {
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async (fn: () => Promise<CallRes>) => {
    setSaving(true); setErr(null);
    const r = await fn();
    setSaving(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };
  return { saving, err, setErr, save };
}

// ── small shared bits ───────────────────────────────────────────────────────
export function Gate({ hd, what, children }: { hd: { data: any; loading: boolean; error: string | null }; what: string; children: ReactNode }) {
  if (hd.loading && !hd.data) return <Loading what={what} />;
  if (hd.error && !hd.data) return <ErrorBanner msg={hd.error} />;
  return <>{children}</>;
}

export function IconBtn({ title, onClick, danger, disabled, children }: {
  title: string; onClick: () => void; danger?: boolean; disabled?: boolean; children: ReactNode;
}) {
  return (
    <button type="button" title={title} aria-label={title} onClick={onClick} disabled={disabled}
      className={`grid h-7 w-7 place-items-center rounded-lg transition focus-visible:outline-none focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-50 ${danger ? "text-rose-500 hover:bg-rose-50 focus-visible:ring-rose-300" : "text-slate-400 hover:bg-slate-100 hover:text-slate-700 focus-visible:ring-[var(--color-base)]/40"}`}>
      {children}
    </button>
  );
}

export function Pill({ on, onLabel = "Enabled", offLabel = "Retired" }: { on: boolean; onLabel?: string; offLabel?: string }) {
  return (
    <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${on ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-500"}`}>
      {on ? onLabel : offLabel}
    </span>
  );
}

// an empty cell says so in words, never a bare dash
export function Muted({ children }: { children: ReactNode }) {
  return <span className="text-slate-400">{children === "—" ? "Not set" : children}</span>;
}

export function toList(v: any, key: string): any[] {
  return Array.isArray(v?.[key]) ? v[key] : [];
}

export function numOrNull(s: string): number | null {
  const t = s.trim();
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
}

/** A real grid: axis titles, row + column headers, evenly sized bordered cells. */
export function MatrixGrid({ rows, cols, rowLabel, colLabel, cell }: {
  rows: string[]; cols: string[]; rowLabel: string; colLabel: string; cell: (r: string, c: string) => ReactNode;
}) {
  return (
    <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
      <table className="w-full border-collapse text-sm">
        <thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
          <tr>
            <th rowSpan={2} className="w-36 border-b border-r border-slate-200 px-4 py-2.5 text-left align-bottom font-semibold">
              {rowLabel} <span aria-hidden="true">↓</span>
            </th>
            <th colSpan={Math.max(cols.length, 1)} className="border-b border-slate-200 px-4 py-2 text-center font-semibold">
              {colLabel} <span aria-hidden="true">→</span>
            </th>
          </tr>
          <tr>
            {cols.map((c) => (
              <th key={c} scope="col" className="min-w-[130px] border-b border-l border-slate-200 px-4 py-2 text-center font-medium normal-case tracking-normal text-slate-700 first:border-l-0">
                {levelLabel(c)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r} className="border-b border-slate-100 last:border-b-0">
              <th scope="row" className="border-r border-slate-200 bg-slate-50/70 px-4 py-3 text-left font-medium text-[var(--color-text)]">{levelLabel(r)}</th>
              {cols.map((c, ci) => (
                <td key={c} className={`px-3 py-2.5 align-middle ${ci > 0 ? "border-l border-slate-100" : ""}`}>{cell(r, c)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function AddLevel({ label, onAdd }: { label: string; onAdd: (v: string) => void }) {
  const [v, setV] = useState("");
  const submit = () => { const t = v.trim(); if (!t) return; onAdd(t); setV(""); };
  return (
    <div className="flex items-center gap-2">
      <Input value={v} onChange={(e) => setV(e.target.value)} placeholder={label} aria-label={label}
        onKeyDown={(e) => { if (e.key === "Enter") submit(); }} className="!w-44" />
      <Btn variant="ghost" icon={<Plus size={14} />} onClick={submit} disabled={!v.trim()}>Add</Btn>
    </div>
  );
}

/** Footer strip under a matrix: add a new row/column level. */
export function AxisAdders({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl border border-dashed border-slate-200 bg-slate-50/50 px-4 py-3">
      <span className="text-xs font-semibold uppercase tracking-wide text-slate-400">Extend the grid</span>
      {children}
    </div>
  );
}

/** First-run empty state with the create action right in it. */
export function EmptyAction({ icon: Icon, title, hint, action }: {
  icon: LucideIcon; title: string; hint: string; action: ReactNode;
}) {
  return (
    <div className="rounded-xl border border-dashed border-slate-300 bg-white py-14 text-center">
      <div className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-[var(--color-base)]/10 text-[var(--color-base)]">
        <Icon size={24} strokeWidth={1.75} />
      </div>
      <p className="font-medium text-slate-700">{title}</p>
      <p className="mx-auto mt-1 mb-4 max-w-sm text-sm text-slate-400">{hint}</p>
      <div className="flex justify-center">{action}</div>
    </div>
  );
}

