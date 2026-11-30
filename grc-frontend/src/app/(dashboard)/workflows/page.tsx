'use client';

// Workflows — CAIVA automation. Three tabs:
//   Workflows  every workflow: trigger, on/off, last run; create, open builder, run, delete
//   Runs       execution history across workflows (click for the step trace)
//   Approvals  decisions waiting on me
// Backend: /workflows (grc/modules/workflows).
import React, { useMemo, useState } from 'react';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { BarChart3, CheckCircle2, Copy, Download, History, Inbox, Loader2, Pencil, Play, Plus, ScrollText, Search, Upload, Trash2, Workflow as WorkflowIcon, XCircle, Zap, LayoutTemplate, Settings2, type LucideIcon } from 'lucide-react';
import { useToast } from '@/components/ui';
import { useQueryParam } from '@/lib/useQueryParam';
import { downloadJson, workflowsApi, wfError, type Catalog, type TriggerType, type Workflow } from '@/lib/workflowsApi';
import { ACCENT, EmptyBlock, PanelShell, btnPrimary, btnRow, fmtWhen } from '../reports/shared';
import RunDetail, { StatusChip } from './_components/RunDetail';
import { RunsTable, triggerSummary } from './_components/RunsTable';
import TemplatesTab, { TRIGGER_LABEL, ToolbarSearch, ToolbarSelect } from './_components/TemplatesTab';
import InsightsTab from './_components/InsightsTab';
import ActivityLog from './_components/ActivityLog';
import SettingsTab from './_components/SettingsTab';
import { ListGuide, RunsGuide } from './_components/HowItWorks';
import { RowActionsMenu } from '../vulnerabilities/_workspace/RowActionsMenu';

const TAB_IDS = ['workflows', 'templates', 'runs', 'approvals', 'insights', 'activity', 'settings'] as const;
type TabId = (typeof TAB_IDS)[number];
const TABS: { id: TabId; label: string; icon: LucideIcon }[] = [
  { id: 'workflows', label: 'Workflows', icon: WorkflowIcon },
  { id: 'templates', label: 'Templates', icon: LayoutTemplate },
  { id: 'runs', label: 'Runs', icon: History },
  { id: 'approvals', label: 'My approvals', icon: Inbox },
  { id: 'insights', label: 'Insights', icon: BarChart3 },
  { id: 'activity', label: 'Activity', icon: ScrollText },
  { id: 'settings', label: 'Settings', icon: Settings2 },
];



const lastRun = (w: Workflow) => (w.last_run_at ? Date.parse(w.last_run_at) : 0);
const LIST_SORT: Record<string, (a: Workflow, b: Workflow) => number> = {
  az: (a, b) => a.name.localeCompare(b.name),
  za: (a, b) => b.name.localeCompare(a.name),
  recent: (a, b) => lastRun(b) - lastRun(a) || a.name.localeCompare(b.name),
  oldest: (a, b) => lastRun(a) - lastRun(b) || a.name.localeCompare(b.name),
};

function categoryOf(w: Workflow, catalog?: Catalog): string {
  return (w.trigger_type === 'event' && catalog?.triggers.find((t) => t.event === w.trigger_event)?.module) || 'General';
}

function WorkflowsTab({ onOpenRun }: { onOpenRun: (id: number) => void }) {
  const router = useRouter();
  const qc = useQueryClient();
  const { toast } = useToast();
  const [busy, setBusy] = useState<number | 'new' | null>(null);
  const { data: catalog } = useQuery({ queryKey: ['wf-catalog'], queryFn: workflowsApi.catalog, staleTime: 300000 });
  const { data, isLoading } = useQuery({ queryKey: ['wf-list'], queryFn: workflowsApi.list });
  const refresh = () => qc.invalidateQueries({ queryKey: ['wf-list'] });
  const [q, setQ] = useState('');
  const [cat, setCat] = useState('');
  const [trig, setTrig] = useState('');
  const [state, setState] = useState('');
  const [sort, setSort] = useState('az');

  // each filter's counts reflect the other filters
  const view = useMemo(() => {
    const all = data ?? [];
    const needle = q.trim().toLowerCase();
    const match = (w: Workflow, skip?: 'cat' | 'trig' | 'state') =>
      (!needle || `${w.name} ${w.description ?? ''}`.toLowerCase().includes(needle))
      && (skip === 'cat' || !cat || categoryOf(w, catalog) === cat)
      && (skip === 'trig' || !trig || w.trigger_type === trig)
      && (skip === 'state' || !state || (state === 'on') === w.enabled);
    const countBy = (skip: 'cat' | 'trig' | 'state', key: (w: Workflow) => string) => {
      const m: Record<string, number> = {};
      all.filter((w) => match(w, skip)).forEach((w) => { m[key(w)] = (m[key(w)] ?? 0) + 1; });
      return m;
    };
    return {
      rows: all.filter((w) => match(w)).sort(LIST_SORT[sort] ?? LIST_SORT.az),
      catCounts: countBy('cat', (w) => categoryOf(w, catalog)),
      trigCounts: countBy('trig', (w) => w.trigger_type),
      stateCounts: countBy('state', (w) => (w.enabled ? 'on' : 'off')),
    };
  }, [data, catalog, q, cat, trig, state, sort]);
  const filtered = !!(q || cat || trig || state);

  const create = async () => {
    setBusy('new');
    try {
      const wf = await workflowsApi.create({ name: 'Untitled workflow' });
      router.push(`/workflows/${wf.id}`);
    } catch (e) {
      toast({ title: 'Could not create', message: wfError(e), type: 'error' });
      setBusy(null);
    }
  };
  const toggle = async (w: Workflow) => {
    setBusy(w.id);
    try {
      await workflowsApi.update(w.id, { enabled: !w.enabled });
      refresh();
    } catch (e) {
      toast({ title: w.enabled ? 'Could not disable' : 'Cannot enable yet', message: wfError(e), type: 'error', duration: 10000 });
    } finally {
      setBusy(null);
    }
  };
  const runNow = async (w: Workflow) => {
    // Event/webhook steps read {{payload.*}}; running with {} just fails them. Send the user to the
    // builder's Test run box (pre-filled with the trigger's fields) to supply real data first.
    if (w.trigger_type === 'event' || w.trigger_type === 'webhook') {
      router.push(`/workflows/${w.id}?test=1`);
      return;
    }
    setBusy(w.id);
    try {
      const r = await workflowsApi.run(w.id, {});
      toast({ title: 'Run started', message: `Run #${r.id}: ${r.status}`, type: 'success' });
      refresh();
      onOpenRun(r.id);
    } catch (e) {
      toast({ title: 'Could not run', message: wfError(e), type: 'error', duration: 10000 });
    } finally {
      setBusy(null);
    }
  };
  const fileRef = React.useRef<HTMLInputElement>(null);
  const importFile = async (f: File | undefined) => {
    if (!f) return;
    setBusy('new');
    try {
      if (f.size > 1_000_000) throw new Error('File is too large (max 1 MB)');
      let doc: unknown;
      try { doc = JSON.parse(await f.text()); } catch { throw new Error('This is not a valid JSON file'); }
      const wf = await workflowsApi.importWorkflow(doc);
      toast({ title: `Imported "${wf.name}" (switched off)`, message: wf.warnings.length ? wf.warnings.join(' · ') : 'Review it, then turn it on.',
        type: wf.warnings.length ? 'warning' : 'success', duration: 10000 });
      router.push(`/workflows/${wf.id}`);
    } catch (e) {
      toast({ title: 'Could not import', message: e instanceof Error && !('response' in e) ? e.message : wfError(e), type: 'error', duration: 10000 });
      setBusy(null);
    } finally {
      if (fileRef.current) fileRef.current.value = '';
    }
  };
  const exportWf = async (w: Workflow) => {
    try {
      downloadJson(await workflowsApi.exportWorkflow(w.id), w.name);
    } catch (e) {
      toast({ title: 'Could not export', message: wfError(e), type: 'error' });
    }
  };
  const duplicate = async (w: Workflow) => {
    setBusy(w.id);
    try {
      const copy = await workflowsApi.duplicate(w.id);
      toast({ title: 'Copy created', message: `${copy.name} (switched off)`, type: 'success' });
      refresh();
    } catch (e) {
      toast({ title: 'Could not duplicate', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };
  const remove = async (w: Workflow) => {
    setBusy(w.id);
    try {
      await workflowsApi.remove(w.id);
      refresh();
    } catch (e) {
      toast({ title: 'Could not delete', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };

  return (
    <PanelShell icon={Zap} title="Workflows"
      description="Automate CAIVA: when something happens (a vulnerability is found, a device appears, a ticket breaches SLA), on a schedule, from a webhook or on demand, run steps across Inventory, Vulnerabilities and Help Desk."
      actions={
        <div className="flex gap-2">
          <input ref={fileRef} type="file" accept="application/json,.json" className="hidden" onChange={(e) => importFile(e.target.files?.[0])} />
          <button className={btnRow + ' px-3 py-2 text-sm'} onClick={() => fileRef.current?.click()} disabled={busy === 'new'}
            title="Create a workflow from an exported .json file (it arrives switched off)">
            <Upload size={14} /> Import
          </button>
          <button className={btnPrimary} style={{ background: ACCENT }} onClick={create} disabled={busy === 'new'}>
            {busy === 'new' ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />} New workflow</button>
        </div>}>
      {isLoading ? (
        <div className="mt-5 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading…</div>
      ) : !data?.length ? (
        <EmptyBlock icon={WorkflowIcon} title="Add your first workflow">Start from a ready flow in the Templates tab, or click New workflow to build your own.</EmptyBlock>
      ) : (
        <>
        <div className="mt-5 flex flex-wrap items-center gap-2">
          <ToolbarSearch value={q} onChange={setQ} placeholder="Search workflows" />
          <ToolbarSelect label="Status" value={state} onChange={setState}
            options={[{ value: '', label: 'Any status' }, { value: 'on', label: `Enabled (${view.stateCounts.on ?? 0})` },
              { value: 'off', label: `Disabled (${view.stateCounts.off ?? 0})` }]} />
          <ToolbarSelect label="Trigger" value={trig} onChange={setTrig}
            options={[{ value: '', label: 'Any trigger' }, ...(Object.keys(TRIGGER_LABEL) as TriggerType[])
              .map((k) => ({ value: k, label: `${TRIGGER_LABEL[k]} (${view.trigCounts[k] ?? 0})` }))]} />
          <ToolbarSelect label="Category" value={cat} onChange={setCat}
            options={[{ value: '', label: 'Any category' }, ...Object.keys(view.catCounts).sort()
              .map((c) => ({ value: c, label: `${c} (${view.catCounts[c]})` }))]} />
          <ToolbarSelect label="Sort" value={sort} onChange={setSort} neutral options={[
            { value: 'az', label: 'Name A–Z' }, { value: 'za', label: 'Name Z–A' },
            { value: 'recent', label: 'Last run: newest' }, { value: 'oldest', label: 'Last run: oldest' }]} />
        </div>
        <div className="mt-3 flex items-baseline gap-2 text-xs text-[var(--color-muted)]">
          <span>{filtered ? `${view.rows.length} of ${data.length} workflows` : `${data.length} workflows`}</span>
          {filtered && (
            <button type="button" className="ml-auto font-medium hover:underline" style={{ color: ACCENT }}
              onClick={() => { setQ(''); setCat(''); setTrig(''); setState(''); }}>Reset filters</button>
          )}
        </div>
        {view.rows.length === 0 ? (
          <EmptyBlock icon={Search} title="No workflows match">Try a different search or filter.</EmptyBlock>
        ) : (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-[var(--color-border)] text-left text-xs uppercase tracking-wide text-[var(--color-muted)]">
                <th className="py-2 pr-3">Name</th><th className="py-2 pr-3">Category</th><th className="py-2 pr-3">Trigger</th><th className="py-2 pr-3">On</th>
                <th className="py-2 pr-3">Last run</th><th className="py-2" />
              </tr>
            </thead>
            <tbody>
              {view.rows.map((w) => (
                <tr key={w.id} className="border-b border-[var(--color-border)] last:border-0">
                  <td className="py-2.5 pr-3">
                    <button className="font-medium text-[var(--color-text)] hover:underline" onClick={() => router.push(`/workflows/${w.id}`)}>{w.name}</button>
                    {w.system && <span className="ml-2 rounded bg-[var(--color-subtle)] px-1.5 text-[11px] text-[var(--color-muted)]">built-in</span>}
                  </td>
                  <td className="py-2.5 pr-3 text-[var(--color-muted)]">{categoryOf(w, catalog)}</td>
                  <td className="py-2.5 pr-3 text-[var(--color-muted)]">{triggerSummary(w, catalog)}</td>
                  <td className="py-2.5 pr-3">
                    <button role="switch" aria-checked={w.enabled} onClick={() => toggle(w)} disabled={busy === w.id}
                      className="relative h-5 w-9 rounded-full transition-colors disabled:opacity-60"
                      style={{ background: w.enabled ? 'var(--color-success)' : 'var(--color-border)' }}
                      title={w.enabled ? 'Enabled' : 'Disabled'}>
                      <span className="absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all" style={{ left: w.enabled ? 18 : 2 }} />
                    </button>
                  </td>
                  <td className="py-2.5 pr-3">
                    {w.last_run_status ? <><StatusChip status={w.last_run_status} /> <span className="text-xs text-[var(--color-muted)]">{fmtWhen(w.last_run_at)}</span></> : <span className="text-[var(--color-muted)]">never</span>}
                  </td>
                  <td className="py-2.5 text-right">
                    <span className="inline-flex items-center gap-1">
                      {!w.system && w.can_run !== false && <button className={btnRow} onClick={() => runNow(w)} disabled={busy === w.id}><Play size={12} /> Run</button>}
                      <RowActionsMenu actions={[
                        { key: 'open', label: 'Open in builder', icon: Pencil, onClick: () => router.push(`/workflows/${w.id}`) },
                        { key: 'dup', label: 'Duplicate', icon: Copy, onClick: () => duplicate(w) },
                        { key: 'exp', label: 'Export (.json)', icon: Download, onClick: () => exportWf(w) },
                        { key: 'del', label: 'Delete', icon: Trash2, variant: 'danger', hidden: w.system || w.can_edit === false,
                          onClick: () => { if (window.confirm(`Delete "${w.name}"? Any run in progress is cancelled. This can't be undone.`)) remove(w); } },
                      ]} />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        )}
        </>
      )}
    </PanelShell>
  );
}

function ApprovalsTab({ onOpenRun }: { onOpenRun: (id: number) => void }) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [busy, setBusy] = useState<number | null>(null);
  const [comment, setComment] = useState<Record<number, string>>({});
  const { data, isLoading } = useQuery({ queryKey: ['wf-approvals'], queryFn: () => workflowsApi.approvals(), refetchInterval: 10000 });
  const decide = async (id: number, decision: 'approve' | 'reject') => {
    setBusy(id);
    try {
      await workflowsApi.decide(id, decision, comment[id]);
      toast({ title: decision === 'approve' ? 'Approved' : 'Rejected', type: 'success' });
      qc.invalidateQueries({ queryKey: ['wf-approvals'] });
      qc.invalidateQueries({ queryKey: ['wf-runs'] });
    } catch (e) {
      toast({ title: 'Could not record the decision', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };
  return (
    <PanelShell icon={Inbox} title="My approvals" description="Workflow steps waiting for your decision.">
      {isLoading ? null : !data?.length ? (
        <EmptyBlock icon={CheckCircle2} title="Nothing waiting on you" />
      ) : (
        <ul className="mt-5 space-y-3">
          {data.map((a) => (
            <li key={a.id} className="rounded-lg border border-[var(--color-border)] p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="font-medium text-[var(--color-text)]">{a.title}</div>
                  {a.message && <p className="mt-1 text-sm text-[var(--color-muted)]">{a.message}</p>}
                  <div className="mt-1 text-xs text-[var(--color-muted)]">
                    Requested {fmtWhen(a.created_at)}{a.due_at ? ` · due ${fmtWhen(a.due_at)}` : ''} ·{' '}
                    <button className="underline" onClick={() => onOpenRun(a.run_id)}>run #{a.run_id}</button>
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <input className="w-48 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 py-1 text-xs"
                    placeholder="Comment (optional)" value={comment[a.id] ?? ''} onChange={(e) => setComment({ ...comment, [a.id]: e.target.value })} />
                  <button className={btnRow} disabled={busy === a.id} onClick={() => decide(a.id, 'approve')} style={{ color: 'var(--color-success)' }}>
                    <CheckCircle2 size={13} /> Approve</button>
                  <button className={btnRow} disabled={busy === a.id} onClick={() => decide(a.id, 'reject')} style={{ color: 'var(--color-danger)' }}>
                    <XCircle size={13} /> Reject</button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </PanelShell>
  );
}

export default function WorkflowsPage() {
  // push, not replace: each tab is its own Back step (Runs -> Back -> Templates)
  const [tab, setTab] = useQueryParam<TabId>('tab', 'workflows', TAB_IDS);
  const [runId, setRunId] = useState<number | null>(null);
  return (
    <div className="space-y-4">
      <div role="tablist" aria-label="Workflows" className="flex flex-wrap gap-1 border-b border-[var(--color-border)]">
        {TABS.map((t) => {
          const active = tab === t.id;
          return (
            <button key={t.id} role="tab" aria-selected={active} onClick={() => setTab(t.id)}
              className="-mb-px inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2.5 text-sm font-medium transition-colors"
              style={active ? { borderColor: 'var(--color-base)', color: 'var(--color-base)' } : { borderColor: 'transparent', color: 'var(--color-muted)' }}>
              <t.icon size={15} /> {t.label}
            </button>
          );
        })}
      </div>
      {(tab === 'workflows' || tab === 'templates') && <ListGuide />}
      {tab === 'runs' && <RunsGuide />}
      {tab === 'workflows' && <WorkflowsTab onOpenRun={setRunId} />}
      {tab === 'templates' && <TemplatesTab />}
      {tab === 'runs' && (
        <PanelShell icon={History} title="Runs" description="Every workflow execution, newest first. Click a run for its step-by-step trace.">
          <RunsTable onOpenRun={setRunId} />
        </PanelShell>
      )}
      {tab === 'approvals' && <ApprovalsTab onOpenRun={setRunId} />}
      {tab === 'insights' && <InsightsTab />}
      {tab === 'activity' && (
        <PanelShell icon={ScrollText} title="Activity" description="Who created, changed, turned on, ran, approved or deleted which workflow, newest first.">
          <ActivityLog />
        </PanelShell>
      )}
      {tab === 'settings' && <SettingsTab />}
      {runId != null && <RunDetail runId={runId} onClose={() => setRunId(null)} />}
    </div>
  );
}
