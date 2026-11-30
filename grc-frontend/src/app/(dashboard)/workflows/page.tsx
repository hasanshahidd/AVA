'use client';

// Workflows — CAIVA automation. Three tabs:
//   Workflows  every workflow: trigger, on/off, last run; create, open builder, run, delete
//   Runs       execution history across workflows (click for the step trace)
//   Approvals  decisions waiting on me
// Backend: /workflows (grc/modules/workflows).
import React, { useState } from 'react';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, History, Inbox, Loader2, Play, Plus, Trash2, Workflow as WorkflowIcon, XCircle, Zap, LayoutTemplate, type LucideIcon } from 'lucide-react';
import { useToast } from '@/components/ui';
import { useQueryParam } from '@/lib/useQueryParam';
import { workflowsApi, wfError, type Catalog, type Workflow } from '@/lib/workflowsApi';
import { ACCENT, ConfirmButton, EmptyBlock, PanelShell, btnPrimary, btnRow, fmtWhen } from '../reports/shared';
import RunDetail, { StatusChip } from './_components/RunDetail';
import { RunsTable, triggerSummary } from './_components/RunsTable';
import TemplatesTab from './_components/TemplatesTab';
import { ListGuide, RunsGuide } from './_components/HowItWorks';

const TAB_IDS = ['workflows', 'templates', 'runs', 'approvals'] as const;
type TabId = (typeof TAB_IDS)[number];
const TABS: { id: TabId; label: string; icon: LucideIcon }[] = [
  { id: 'workflows', label: 'Workflows', icon: WorkflowIcon },
  { id: 'templates', label: 'Templates', icon: LayoutTemplate },
  { id: 'runs', label: 'Runs', icon: History },
  { id: 'approvals', label: 'My approvals', icon: Inbox },
];

function WorkflowsTab({ onOpenRun }: { onOpenRun: (id: number) => void }) {
  const router = useRouter();
  const qc = useQueryClient();
  const { toast } = useToast();
  const [busy, setBusy] = useState<number | 'new' | null>(null);
  const { data: catalog } = useQuery({ queryKey: ['wf-catalog'], queryFn: workflowsApi.catalog, staleTime: 300000 });
  const { data, isLoading } = useQuery({ queryKey: ['wf-list'], queryFn: workflowsApi.list });
  const refresh = () => qc.invalidateQueries({ queryKey: ['wf-list'] });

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
      actions={<button className={btnPrimary} style={{ background: ACCENT }} onClick={create} disabled={busy === 'new'}>
        {busy === 'new' ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />} New workflow</button>}>
      {isLoading ? (
        <div className="mt-5 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading…</div>
      ) : !data?.length ? (
        <EmptyBlock icon={WorkflowIcon} title="Add your first workflow">Start from a ready flow in the Templates tab, or click New workflow to build your own.</EmptyBlock>
      ) : (
        <div className="mt-5 overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-[var(--color-border)] text-left text-xs uppercase tracking-wide text-[var(--color-muted)]">
                <th className="py-2 pr-3">Name</th><th className="py-2 pr-3">Trigger</th><th className="py-2 pr-3">On</th>
                <th className="py-2 pr-3">Last run</th><th className="py-2" />
              </tr>
            </thead>
            <tbody>
              {data.map((w) => (
                <tr key={w.id} className="border-b border-[var(--color-border)] last:border-0">
                  <td className="py-2.5 pr-3">
                    <button className="font-medium text-[var(--color-text)] hover:underline" onClick={() => router.push(`/workflows/${w.id}`)}>{w.name}</button>
                    {w.system && <span className="ml-2 rounded bg-[var(--color-subtle)] px-1.5 text-[11px] text-[var(--color-muted)]">built-in</span>}
                  </td>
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
                    <span className="inline-flex gap-1">
                      {!w.system && <button className={btnRow} onClick={() => runNow(w)} disabled={busy === w.id}><Play size={12} /> Run</button>}
                      {!w.system && <ConfirmButton label="Delete" confirmLabel="Delete" icon={<Trash2 size={12} />} onConfirm={() => remove(w)} busy={busy === w.id} />}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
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
      {runId != null && <RunDetail runId={runId} onClose={() => setRunId(null)} />}
    </div>
  );
}
