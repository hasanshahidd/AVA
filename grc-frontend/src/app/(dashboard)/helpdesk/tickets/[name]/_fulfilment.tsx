"use client";

/**
 * Service request fulfilment checklist (r14). Tasks come from the catalogue item's task template, or the default
 * "Prepare / Deliver / Confirm with requester". Each task: done tick, title (click to rename), owner (an active
 * agent), status (To do / In progress / Done). Backend: /helpdesk/tickets/{name}/tasks (fulfilment.py); every
 * write returns the whole list, so the card never re-fetches after a change.
 */
import { useCallback, useEffect, useState } from "react";
import { ListChecks, Plus, Trash2 } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Avatar, useHd } from "../../_ui";
import { hdCall } from "../../_admin";
import { confirmDialog } from "../../_confirm";
import { Card, Empty } from "./_kit";

type Status = "todo" | "in_progress" | "done";
export type FulfilmentTask = {
  id: number; title: string; owner: string | null; owner_name: string | null; status: Status;
  done_at: string | null; done_by: string | null; done_by_name?: string | null;
};
type TaskList = { tasks: FulfilmentTask[]; done: number; total: number; next: string | null };

const STATUS: { value: Status; label: string; cls: string }[] = [
  { value: "todo", label: "To do", cls: "border-slate-200 bg-slate-50 text-slate-600" },
  { value: "in_progress", label: "In progress", cls: "border-amber-200 bg-amber-50 text-amber-700" },
  { value: "done", label: "Done", cls: "border-emerald-200 bg-emerald-50 text-emerald-700" },
];

function errText(e: any, fallback: string): string {
  const d = e?.response?.data?.detail;
  return typeof d === "string" && d.length < 200 ? d : fallback;
}

function useTaskList(name: string, enabled: boolean) {
  const path = `/helpdesk/tickets/${encodeURIComponent(name)}/tasks`;
  const [data, setData] = useState<TaskList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(enabled);
  const reload = useCallback(async () => {
    if (!enabled) return;
    try {
      const r = await apiClient.get(path);
      setData(r.data as TaskList); setError(null);
    } catch (e) {
      setError(errText(e, "We couldn't load the tasks. Try again in a moment."));
    } finally { setLoading(false); }
  }, [path, enabled]);
  useEffect(() => { void reload(); }, [reload]);
  return { path, data, setData, error, setError, loading, reload };
}

/** Task progress for the ticket's progress area: {done, total, next, reload}. */
export function useFulfilment(name: string, enabled: boolean) {
  const { data, reload } = useTaskList(name, enabled);
  return { done: data?.done ?? 0, total: data?.total ?? 0, next: data?.next ?? null, reload };
}

export function FulfilmentTasks({ name, canEdit, onChanged }: { name: string; canEdit: boolean; onChanged?: () => void }) {
  const { path, data, setData, error, setError, loading } = useTaskList(name, true);
  const { data: agentsData } = useHd<{ agents: any[] }>("/helpdesk/agents");
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState("");
  const [editing, setEditing] = useState<{ id: number; title: string } | null>(null);

  const agents = (agentsData?.agents || []).filter((a) => a.is_active && a.can_work !== false);

  const call = async (method: "post" | "patch" | "delete", url: string, body?: unknown) => {
    setBusy(true); setError(null);
    const r = await hdCall(method, url, body);
    setBusy(false);
    if (!r.ok) { setError(r.error || "That didn't save. Try again."); return false; }
    if (r.data?.tasks) setData({ tasks: r.data.tasks, done: r.data.done, total: r.data.total, next: r.data.next });
    onChanged?.();
    return true;
  };
  const patch = (t: FulfilmentTask, body: Partial<Pick<FulfilmentTask, "title" | "owner" | "status">>) =>
    call("patch", `${path}/${t.id}`, body);
  const add = async () => {
    const title = draft.trim();
    if (!title) return;
    if (await call("post", path, { title })) setDraft("");
  };
  const remove = async (t: FulfilmentTask) => {
    if (!(await confirmDialog({ title: "Remove task", message: `Remove "${t.title}" from this request?`, confirmLabel: "Remove", danger: true }))) return;
    await call("delete", `${path}/${t.id}`);
  };
  const saveTitle = async (t: FulfilmentTask) => {
    const title = editing?.title.trim() || "";
    setEditing(null);
    if (title && title !== t.title) await patch(t, { title });
  };

  const tasks = data?.tasks || [];
  const done = data?.done ?? 0;
  const total = data?.total ?? 0;
  const pct = total ? Math.round((done / total) * 100) : 0;

  return (
    <Card title="Fulfilment" icon={<ListChecks size={15} className="text-[#005B96]" />}
      actions={total > 0 && <span className="text-[12px] font-semibold text-[#334155]">{done} of {total} tasks done</span>}>
      {total > 0 && (
        <div className="mb-3 h-1.5 overflow-hidden rounded-full bg-slate-100" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Tasks done">
          <div className="h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${pct}%` }} />
        </div>
      )}
      {error && <p role="alert" className="m-0 mb-2 text-[12px] text-rose-600">{error}</p>}
      {loading && !data ? (
        <p className="m-0 text-[12px] text-slate-400">Loading tasks…</p>
      ) : tasks.length === 0 ? (
        data && <Empty title="No tasks yet">{canEdit ? "Add the first task below." : undefined}</Empty>
      ) : (
        <ul className="m-0 flex list-none flex-col divide-y divide-[#EEF1F5] p-0">
          {tasks.map((t) => {
            const isDone = t.status === "done";
            const chip = STATUS.find((s) => s.value === t.status) || STATUS[0];
            const ownerOpts = t.owner && !agents.some((a) => a.email === t.owner)
              ? [...agents, { email: t.owner, agent_name: t.owner_name || t.owner }] : agents;
            return (
              <li key={t.id} className="flex flex-wrap items-center gap-2 py-2 sm:flex-nowrap">
                <input type="checkbox" checked={isDone} disabled={!canEdit || busy} aria-label={`Mark "${t.title}" ${isDone ? "not done" : "done"}`}
                  onChange={() => patch(t, { status: isDone ? "todo" : "done" })}
                  className="h-4 w-4 shrink-0 cursor-pointer accent-emerald-600 disabled:cursor-default" />
                <div className="min-w-0 flex-1">
                  {editing?.id === t.id ? (
                    <input autoFocus value={editing.title} maxLength={120} aria-label="Task name"
                      onChange={(e) => setEditing({ id: t.id, title: e.target.value })}
                      onBlur={() => saveTitle(t)}
                      onKeyDown={(e) => { if (e.key === "Enter") void saveTitle(t); if (e.key === "Escape") setEditing(null); }}
                      className="h-7 w-full rounded-md border border-[#005B96] px-2 text-[12.5px] outline-none" />
                  ) : (
                    <button type="button" disabled={!canEdit} title={canEdit ? "Click to rename" : t.title}
                      onClick={() => setEditing({ id: t.id, title: t.title })}
                      className={`block w-full truncate text-left text-[12.5px] disabled:cursor-default ${isDone ? "text-slate-400 line-through" : "text-[#0F172A]"} ${canEdit ? "hover:text-[#005B96]" : ""}`}>
                      {t.title}
                    </button>
                  )}
                  {isDone && t.done_by_name && <div className="text-[11px] text-slate-400">Done by {t.done_by_name}</div>}
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                  <Avatar name={t.owner_name || "?"} size={20} />
                  {canEdit ? (
                    <select value={t.owner || ""} disabled={busy} aria-label={`Owner of "${t.title}"`}
                      onChange={(e) => patch(t, { owner: e.target.value || null })}
                      className="h-7 max-w-[140px] truncate rounded-md border border-[#E2E5EC] bg-white px-1.5 text-[12px] text-[#334155]">
                      <option value="">Unassigned</option>
                      {ownerOpts.map((a) => <option key={a.email} value={a.email}>{a.agent_name || a.email}</option>)}
                    </select>
                  ) : (
                    <span className="max-w-[140px] truncate text-[12px] text-[#334155]" title={t.owner_name || undefined}>{t.owner_name || "Unassigned"}</span>
                  )}
                </div>
                {canEdit ? (
                  <select value={t.status} disabled={busy} aria-label={`Status of "${t.title}"`}
                    onChange={(e) => patch(t, { status: e.target.value as Status })}
                    className={`h-7 shrink-0 rounded-full border px-2 text-[11.5px] font-semibold ${chip.cls}`}>
                    {STATUS.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
                  </select>
                ) : (
                  <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[11.5px] font-semibold ${chip.cls}`}>{chip.label}</span>
                )}
                {canEdit && (
                  <button type="button" onClick={() => remove(t)} disabled={busy} aria-label={`Remove "${t.title}"`} title="Remove task"
                    className="shrink-0 rounded p-1 text-slate-300 hover:bg-rose-50 hover:text-rose-500 disabled:opacity-40">
                    <Trash2 size={14} />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {canEdit && data && (
        <div className="mt-2 flex items-center gap-2">
          <input value={draft} maxLength={120} placeholder="Add task" aria-label="New task name"
            onChange={(e) => setDraft(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void add(); }}
            className="h-8 min-w-0 flex-1 rounded-lg border border-[#E2E5EC] px-2.5 text-[12.5px] outline-none focus:border-[#005B96]" />
          <button type="button" onClick={add} disabled={busy || !draft.trim()}
            className="inline-flex h-8 items-center gap-1 rounded-lg bg-[#005B96] px-3 text-[12.5px] font-medium text-white hover:bg-[#014A81] disabled:opacity-40">
            <Plus size={14} /> Add
          </button>
        </div>
      )}
    </Card>
  );
}
