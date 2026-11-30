'use client';

// Audit log: who created, changed, enabled, ran, approved or deleted which workflow, and when.
import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { Loader2, ScrollText } from 'lucide-react';
import { workflowsApi, type AuditEntry } from '@/lib/workflowsApi';
import { EmptyBlock, fmtWhen } from '../../reports/shared';

const VERB: Record<string, string> = {
  created: 'created', updated: 'changed', enabled: 'turned on', disabled: 'turned off', deleted: 'deleted',
  run: 'ran', simulated: 'simulated', run_cancelled: 'cancelled a run of', run_resumed: 'resumed a run of',
  approval_decided: 'decided an approval in', version_restored: 'restored an older version of',
  saved_as_template: 'saved as a template', duplicated: 'created a copy:', exported: 'exported',
  imported: 'imported', access_changed: 'changed who can edit/run', webhook_secret_rotated: 'rotated the webhook secret of',
  settings_changed: 'changed workflow settings',
};

function detailText(a: AuditEntry): string {
  const d = a.detail ?? {};
  if (a.action === 'updated' && Array.isArray(d.fields)) return `${(d.fields as string[]).join(', ')}${d.version ? ` → version ${d.version}` : ''}`;
  if (a.action === 'approval_decided') return `${String(d.approval ?? '')}: ${String(d.decision ?? '')}`;
  if (a.action === 'version_restored') return `from version ${String(d.from_version)}`;
  if (a.action === 'run_resumed') return d.skip ? 'skipped the failed step' : 'retried the failed step';
  if (a.action === 'imported' && Array.isArray(d.warnings) && d.warnings.length) return (d.warnings as string[]).join(' · ');
  if (a.action === 'saved_as_template') return `${String(d.template ?? '')} (${String(d.category ?? '')})`;
  if (a.action === 'settings_changed') {
    if (d.secret_set) return `saved secret ${String(d.secret_set)}`;
    if (d.secret_deleted) return `deleted secret ${String(d.secret_deleted)}`;
    if (Array.isArray(d.allowed_hosts)) return `allowed hosts: ${(d.allowed_hosts as string[]).join(', ') || 'none'}`;
  }
  return '';
}

export default function ActivityLog({ workflowId, compact }: { workflowId?: number; compact?: boolean }) {
  const { data, isLoading } = useQuery({ queryKey: ['wf-audit', workflowId ?? 'all'], queryFn: () => workflowsApi.audit(workflowId, 200),
    refetchInterval: 30000 });
  if (isLoading) return <div className="flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={15} className="animate-spin" /> Loading…</div>;
  if (!data?.length) return <EmptyBlock icon={ScrollText} title="No activity yet" />;
  return (
    <ol className={compact ? 'space-y-1.5' : 'mt-4 divide-y divide-[var(--color-border)]'}>
      {data.map((a) => {
        const extra = detailText(a);
        return (
          <li key={a.id} className={compact ? 'rounded-lg border border-[var(--color-border)] p-2 text-xs' : 'flex flex-wrap items-baseline gap-x-2 py-2 text-sm'}>
            <span className="font-medium text-[var(--color-text)]">{a.user_name}</span>{' '}
            <span className="text-[var(--color-muted)]">{VERB[a.action] ?? a.action}</span>{' '}
            {!workflowId && <span className="text-[var(--color-text)]">{a.workflow_name ?? `#${a.workflow_id}`}</span>}
            {a.run_id ? <span className="text-[var(--color-muted)]"> · run #{a.run_id}</span> : null}
            {extra && <span className="text-[var(--color-muted)]"> · {extra}</span>}
            <span className={`${compact ? 'block' : 'ml-auto'} text-xs text-[var(--color-muted)]`}>{fmtWhen(a.at)}</span>
          </li>
        );
      })}
    </ol>
  );
}
