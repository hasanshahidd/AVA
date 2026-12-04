'use client';

// Workflow insights: how automation is doing over a period. Stat tiles for the headline numbers,
// one stacked bar chart of runs per day (status colours: completed / failed / other, with a legend
// and hover tooltip), and the most-run / most-failing workflows.
import React, { useState } from 'react';
import { useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { BarChart3, Loader2 } from 'lucide-react';
import { workflowsApi } from '@/lib/workflowsApi';
import { EmptyBlock, PanelShell } from '../../reports/shared';
import { ToolbarSelect } from './TemplatesTab';

const SERIES = [
  { key: 'completed', label: 'Completed', color: 'var(--color-success)' },
  { key: 'failed', label: 'Failed', color: 'var(--color-danger)' },
  { key: 'other', label: 'In progress / cancelled', color: 'var(--color-muted)' },
] as const;

function duration(s: number | null): string {
  if (s == null) return '—';
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} h`;
}

function Tile({ label, value, hint }: { label: string; value: React.ReactNode; hint?: string }) {
  return (
    <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-4">
      <div className="text-xs font-medium text-[var(--color-muted)]">{label}</div>
      <div className="mt-1 text-2xl font-semibold tabular-nums text-[var(--color-text)]">{value}</div>
      {hint && <div className="mt-0.5 text-[11px] text-[var(--color-muted)]">{hint}</div>}
    </div>
  );
}

function WorkflowTable({ title, rows, metric }: {
  title: string; rows: { workflow_id: number; name: string; runs: number; failed: number; success_rate: number | null }[];
  metric: 'runs' | 'failed';
}) {
  const router = useRouter();
  return (
    <div className="rounded-xl border border-[var(--color-border)] p-4">
      <h3 className="mb-2 text-sm font-semibold text-[var(--color-text)]">{title}</h3>
      {!rows.length ? <p className="text-sm text-[var(--color-muted)]">Nothing here for this period.</p> : (
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-[var(--color-muted)]"><th className="py-1">Workflow</th>
            <th className="py-1 text-right">{metric === 'runs' ? 'Runs' : 'Failed'}</th><th className="py-1 text-right">Success</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.workflow_id} className="border-t border-[var(--color-border)]">
                <td className="py-1.5"><button className="text-left hover:underline" onClick={() => router.push(`/workflows/${r.workflow_id}`)}>{r.name}</button></td>
                <td className="py-1.5 text-right tabular-nums">{metric === 'runs' ? r.runs : r.failed}</td>
                <td className="py-1.5 text-right tabular-nums text-[var(--color-muted)]">{r.success_rate == null ? '—' : `${r.success_rate}%`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export default function InsightsTab() {
  const [days, setDays] = useState('30');
  const [table, setTable] = useState(false);
  const { data: st, isLoading } = useQuery({ queryKey: ['wf-stats', days], queryFn: () => workflowsApi.stats(Number(days)), refetchInterval: 60000 });

  return (
    <PanelShell icon={BarChart3} title="Insights" description="How your automation is doing: volume, reliability, speed and the effort it saves."
      actions={<ToolbarSelect label="Period" value={days} onChange={setDays} neutral
        options={[{ value: '7', label: 'Last 7 days' }, { value: '30', label: 'Last 30 days' }, { value: '90', label: 'Last 90 days' }]} />}>
      {isLoading || !st ? (
        <div className="mt-5 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading…</div>
      ) : (
        <>
          <div className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            <Tile label="Runs" value={st.total_runs} hint={st.simulations ? `+ ${st.simulations} simulations` : undefined} />
            <Tile label="Success rate" value={st.success_rate == null ? '—' : `${st.success_rate}%`} hint={`${st.failed} failed`} />
            <Tile label="Average run time" value={duration(st.avg_duration_seconds)} hint="completed runs" />
            <Tile label="Time saved (estimate)" value={`${Math.round(st.minutes_saved_estimate / 60)} h`} hint="≈ 2 min per automated step" />
            <Tile label="Waiting for approval" value={st.pending_approvals} />
            <Tile label="Enabled workflows" value={st.enabled_workflows} hint={st.in_progress ? `${st.in_progress} runs in progress` : undefined} />
          </div>

          <div className="mt-4 rounded-xl border border-[var(--color-border)] p-4">
            <div className="mb-2 flex items-center">
              <h3 className="text-sm font-semibold text-[var(--color-text)]">Runs per day</h3>
              <button className="ml-auto text-xs font-medium text-[var(--color-muted)] hover:underline" onClick={() => setTable(!table)}>
                {table ? 'Show chart' : 'Show as table'}
              </button>
            </div>
            {st.total_runs === 0 ? (
              <EmptyBlock icon={BarChart3} title="No runs in this period" />
            ) : table ? (
              <div className="max-h-72 overflow-auto">
                <table className="w-full text-sm">
                  <thead><tr className="text-left text-xs text-[var(--color-muted)]"><th className="py-1">Day</th>
                    {SERIES.map((s) => <th key={s.key} className="py-1 text-right">{s.label}</th>)}</tr></thead>
                  <tbody>{st.per_day.filter((d) => d.completed + d.failed + d.other > 0).map((d) => (
                    <tr key={d.date} className="border-t border-[var(--color-border)]"><td className="py-1">{d.date}</td>
                      {SERIES.map((s) => <td key={s.key} className="py-1 text-right tabular-nums">{d[s.key]}</td>)}</tr>
                  ))}</tbody>
                </table>
              </div>
            ) : (
              <div className="h-64" role="img" aria-label={`Runs per day for the last ${days} days: ${st.completed} completed, ${st.failed} failed`}>
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={st.per_day} margin={{ top: 4, right: 8, left: -16, bottom: 0 }} barCategoryGap="20%">
                    <CartesianGrid vertical={false} stroke="var(--color-border)" strokeDasharray="0" />
                    <XAxis dataKey="date" tickLine={false} axisLine={false} tick={{ fontSize: 11, fill: 'var(--color-muted)' }}
                      tickFormatter={(d: string) => d.slice(5)} minTickGap={16} />
                    <YAxis allowDecimals={false} tickLine={false} axisLine={false} tick={{ fontSize: 11, fill: 'var(--color-muted)' }} />
                    <Tooltip cursor={{ fill: 'var(--color-subtle)' }}
                      contentStyle={{ borderRadius: 8, border: '1px solid var(--color-border)', fontSize: 12, background: 'var(--color-surface)', color: 'var(--color-text)' }} />
                    <Legend iconType="square" iconSize={10} wrapperStyle={{ fontSize: 12, color: 'var(--color-text)' }} />
                    {SERIES.map((s, i) => (
                      <Bar key={s.key} dataKey={s.key} name={s.label} stackId="runs" fill={s.color} stroke="var(--color-surface)" strokeWidth={1}
                        radius={i === SERIES.length - 1 ? [4, 4, 0, 0] : 0} maxBarSize={28} />
                    ))}
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </div>

          <div className="mt-4 grid gap-4 lg:grid-cols-2">
            <WorkflowTable title="Most run" rows={st.most_run} metric="runs" />
            <WorkflowTable title="Most failures" rows={st.most_failing} metric="failed" />
          </div>
        </>
      )}
    </PanelShell>
  );
}
