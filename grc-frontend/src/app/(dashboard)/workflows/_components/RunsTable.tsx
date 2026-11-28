'use client';

import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { History, Loader2 } from 'lucide-react';
import { workflowsApi, type Catalog, type Workflow } from '@/lib/workflowsApi';
import { EmptyBlock, fmtWhen } from '../../reports/shared';
import { StatusChip } from './RunDetail';

export function triggerSummary(w: Pick<Workflow, 'trigger_type' | 'trigger_event' | 'schedule_cron'>, catalog?: Catalog): string {
  if (w.trigger_type === 'event') {
    const t = catalog?.triggers.find((x) => x.event === w.trigger_event);
    return t ? `When: ${t.label}` : `When: ${w.trigger_event ?? '—'}`;
  }
  if (w.trigger_type === 'schedule') return `Schedule: ${w.schedule_cron ?? '—'} (UTC)`;
  if (w.trigger_type === 'webhook') return 'Incoming webhook';
  return 'Manual';
}

export function RunsTable({ workflowId, onOpenRun }: { workflowId?: number; onOpenRun: (id: number) => void }) {
  const { data, isLoading } = useQuery({
    queryKey: ['wf-runs', workflowId ?? 'all'],
    queryFn: () => workflowsApi.runs(workflowId ? { workflow_id: workflowId } : undefined),
    refetchInterval: 5000,
  });
  if (isLoading) return <div className="mt-4 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading…</div>;
  if (!data?.length) return <EmptyBlock icon={History} title="No runs yet" />;
  return (
    <div className="mt-4 overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-[var(--color-border)] text-left text-xs uppercase tracking-wide text-[var(--color-muted)]">
            <th className="py-2 pr-3">Run</th>{!workflowId && <th className="py-2 pr-3">Workflow</th>}
            <th className="py-2 pr-3">Trigger</th><th className="py-2 pr-3">Status</th><th className="py-2 pr-3">Started</th><th className="py-2">Problem</th>
          </tr>
        </thead>
        <tbody>
          {data.map((r) => (
            <tr key={r.id} className="cursor-pointer border-b border-[var(--color-border)] last:border-0 hover:bg-[var(--color-subtle)]" onClick={() => onOpenRun(r.id)}>
              <td className="py-2 pr-3 font-mono text-xs">#{r.id}{r.parent_run_id ? ` ↳ #${r.parent_run_id}` : ''}</td>
              {!workflowId && <td className="py-2 pr-3">{r.workflow_name}</td>}
              <td className="py-2 pr-3 text-[var(--color-muted)]">{r.event_name ?? r.trigger_type}</td>
              <td className="py-2 pr-3"><StatusChip status={r.status} /></td>
              <td className="py-2 pr-3 text-[var(--color-muted)]">{fmtWhen(r.created_at)}</td>
              <td className="max-w-xs truncate py-2 text-xs text-[var(--color-danger)]" title={r.error ?? ''}>{r.error}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

