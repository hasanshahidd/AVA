'use client';

// Version history: every saved definition of a workflow, what changed against the current one,
// and Restore (which saves the old definition as a NEW version, so nothing is ever lost).
import React, { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { History, Loader2, RotateCcw, X } from 'lucide-react';
import { useToast } from '@/components/ui';
import { workflowsApi, wfError, type Workflow } from '@/lib/workflowsApi';
import { diffVersions, type VersionDiff } from '@/lib/workflowDiff';
import { ACCENT, btnRow, fmtWhen } from '../../reports/shared';

function DiffSummary({ d }: { d: VersionDiff }) {
  const parts: React.ReactNode[] = [];
  if (d.name) parts.push(<li key="n">Different name</li>);
  if (d.trigger) parts.push(<li key="t">Different trigger settings</li>);
  if (d.added.length) parts.push(<li key="a">Current has {d.added.length} step(s) this version doesn&rsquo;t: {d.added.join(', ')}</li>);
  if (d.removed.length) parts.push(<li key="r">This version has {d.removed.length} step(s) since removed: {d.removed.join(', ')}</li>);
  if (d.changed.length) parts.push(<li key="c">Settings differ in: {d.changed.join(', ')}</li>);
  if (d.links) parts.push(<li key="l">Steps are connected differently</li>);
  if (!parts.length) return <p className="text-xs text-[var(--color-muted)]">Same as the current version.</p>;
  return <ul className="list-disc space-y-0.5 pl-4 text-xs text-[var(--color-text)]">{parts}</ul>;
}

export default function VersionHistory({ wf, dirty, onClose, onRestored }: {
  wf: Workflow; dirty: boolean; onClose: () => void; onRestored: () => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const { data, isLoading } = useQuery({ queryKey: ['wf-versions', wf.id], queryFn: () => workflowsApi.versions(wf.id) });
  const { data: detail } = useQuery({
    queryKey: ['wf-version', wf.id, open], queryFn: () => workflowsApi.version(wf.id, open!), enabled: open != null,
  });

  const restore = async (v: number) => {
    if (dirty && !window.confirm('You have unsaved changes in the builder. Restoring replaces them. Continue?')) return;
    setBusy(v);
    try {
      const r = await workflowsApi.restoreVersion(wf.id, v);
      qc.invalidateQueries({ queryKey: ['wf', wf.id] });
      qc.invalidateQueries({ queryKey: ['wf-versions', wf.id] });
      qc.invalidateQueries({ queryKey: ['wf-list'] });
      toast({
        title: `Restored version ${v}`,
        message: r.disabled ? 'Saved as a new version. It was switched off because it needs fixing before it can run.'
          : `Saved as version ${r.version}.`,
        type: r.disabled ? 'warning' : 'success', duration: 8000,
      });
      onRestored();
    } catch (e) {
      toast({ title: 'Could not restore', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-[var(--color-overlay)]" onClick={onClose}>
      <aside role="dialog" aria-label="Version history" className="h-full w-full max-w-md overflow-y-auto bg-[var(--color-surface)] p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}>
        <div className="mb-1 flex items-center gap-2">
          <History size={17} style={{ color: ACCENT }} />
          <h2 className="text-base font-semibold text-[var(--color-text)]">Version history</h2>
          <button className={`${btnRow} ml-auto`} onClick={onClose} aria-label="Close"><X size={14} /></button>
        </div>
        <p className="mb-4 text-xs text-[var(--color-muted)]">Every save of the trigger or steps is kept. Restoring saves the old one as a new version, so nothing is lost.</p>
        {isLoading ? (
          <div className="flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={15} className="animate-spin" /> Loading…</div>
        ) : !data?.length ? (
          <p className="text-sm text-[var(--color-muted)]">No history yet. It starts with the next save.</p>
        ) : (
          <ol className="space-y-2">
            {data.map((v) => {
              const current = v.version === wf.version;
              return (
                <li key={v.version} className="rounded-lg border border-[var(--color-border)] p-3"
                  style={current ? { borderColor: ACCENT } : undefined}>
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-semibold text-[var(--color-text)]">Version {v.version}</span>
                    {current && <span className="rounded-full px-2 py-0.5 text-[10px] font-semibold text-white" style={{ background: ACCENT }}>Current</span>}
                    <span className="ml-auto text-xs text-[var(--color-muted)]">{fmtWhen(v.created_at)}</span>
                  </div>
                  <div className="mt-0.5 text-xs text-[var(--color-muted)]">{v.name} · {v.steps} steps · {v.trigger_type}</div>
                  {!current && (
                    <div className="mt-2 flex gap-1.5">
                      <button className={btnRow} onClick={() => setOpen(open === v.version ? null : v.version)}>
                        {open === v.version ? 'Hide changes' : 'Compare with current'}
                      </button>
                      <button className={btnRow} onClick={() => restore(v.version)} disabled={busy !== null}>
                        {busy === v.version ? <Loader2 size={12} className="animate-spin" /> : <RotateCcw size={12} />} Restore
                      </button>
                    </div>
                  )}
                  {open === v.version && (
                    <div className="mt-2 rounded-md bg-[var(--color-subtle)] p-2">
                      {detail && detail.version === v.version ? <DiffSummary d={diffVersions(
                        { ...detail, trigger_filter: detail.trigger_filter },
                        { name: wf.name, trigger_type: wf.trigger_type, trigger_event: wf.trigger_event, schedule_cron: wf.schedule_cron,
                          graph: wf.graph, trigger_filter: wf.trigger_filter },
                      )} /> : <Loader2 size={13} className="animate-spin" />}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </aside>
    </div>
  );
}
