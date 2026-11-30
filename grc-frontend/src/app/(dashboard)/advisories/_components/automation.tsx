'use client';

/**
 * Advisory automation on the Advisories page: the status strip (last fetch, next re-check,
 * new today, affected, possibly affected, waiting for review), Fetch now, and the run log.
 * Every count comes from GET /advisories/automation with the ids it counts, so a click opens
 * exactly those advisories (drawer total = the number shown).
 */
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2, RefreshCw, ScrollText, Settings, X } from 'lucide-react';
import { advisoriesApi } from '@/lib/api';
import { Drill } from '@/components/interactive';

export interface AutoRun {
  id: number;
  kind: 'fetch' | 'recheck' | 'scrape';
  source_key: string | null;
  source_name: string | null;
  trigger: string | null;
  started_at: string | null;
  finished_at: string | null;
  ok: boolean | null;
  fetched: number;
  created: number;
  updated: number;
  advisory_ids: number[];
  affected: number;
  newly_affected: number[];
  error: string | null;
}

export interface AutoSource {
  key: string;
  name: string;
  kind: string;
  region: string;
  enabled: boolean;
  minutes: number;
  default_minutes: number;
  last_run: AutoRun | null;
  next_at: string | null;
}

export interface AutomationStatus {
  enabled: boolean;
  recheck_minutes: number;
  min_minutes: number;
  run_requested_at: string | null;
  sources: AutoSource[];
  pdf_sources: AutoSource[];
  recheck: { last: AutoRun | null; next_at: string | null };
  today: { new_ids: number[]; fetches: number; failed: number };
  affected_ids: number[];
  possible_ids: number[];
  pending_ids: number[];
}

export function useAutomation() {
  return useQuery({
    queryKey: ['advisory-automation'],
    queryFn: async () => (await advisoriesApi.automation()).data as AutomationStatus,
    refetchInterval: 30_000,
  });
}

const MIN = 60_000;

/** "just now" / "4 min ago" / "3 h ago" / "2 Nov" */
export function ago(iso?: string | null): string {
  if (!iso) return 'never';
  const ms = Date.now() - new Date(iso).getTime();
  if (ms < MIN) return 'just now';
  if (ms < 60 * MIN) return `${Math.round(ms / MIN)} min ago`;
  if (ms < 24 * 60 * MIN) return `${Math.round(ms / (60 * MIN))} h ago`;
  return new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

/** "in 12 min" / "within a minute" */
export function until(iso?: string | null): string {
  if (!iso) return 'not scheduled';
  const ms = new Date(iso).getTime() - Date.now();
  if (ms < MIN) return 'within a minute';
  if (ms < 60 * MIN) return `in ${Math.round(ms / MIN)} min`;
  return `in ${Math.round(ms / (60 * MIN))} h`;
}

const TRIGGER: Record<string, string> = {
  schedule: 'on schedule', manual: 'Fetch now', new_items: 'new advisories arrived',
  estate_change: 'findings or assets changed', confirmed: 'a person confirmed it',
};
export const triggerText = (t?: string | null) => (t ? TRIGGER[t] ?? t : '');

/** A count that opens exactly these advisories; a plain 0 when there are none. */
export function AdvCount({ ids, label, tone = '' }: { ids: number[]; label: string; tone?: string }) {
  if (!ids.length) return <b className="cw-text-muted">0</b>;
  return (
    <Drill entity="advisories" scope="none" filters={{ id: ids.join(',') }} count={ids.length} label={label} title={label}
      variant="text" className={`cursor-pointer border-0 bg-transparent p-0 font-bold underline decoration-dotted ${tone}`}>{ids.length}</Drill>
  );
}

function lastStamp(d?: AutomationStatus): string {
  if (!d) return '';
  return [d.recheck.last?.finished_at, ...[...d.sources, ...(d.pdf_sources ?? [])].map((s) => s.last_run?.finished_at)]
    .filter(Boolean).sort().pop() ?? '';
}

export function AutomationStrip() {
  const qc = useQueryClient();
  const { data, isError } = useAutomation();
  const [logOpen, setLogOpen] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  // When a fetch or re-check finishes, the list, tiles and open advisory refresh by themselves.
  const stamp = lastStamp(data);
  const seen = useRef('');
  useEffect(() => {
    if (stamp && seen.current && stamp !== seen.current) {
      qc.invalidateQueries({ queryKey: ['advisories'] });
      qc.invalidateQueries({ queryKey: ['advisory-affected-assets'] });
      qc.invalidateQueries({ queryKey: ['advisory'] });
    }
    seen.current = stamp;
  }, [stamp, qc]);

  const fetchNow = useMutation({
    mutationFn: () => advisoriesApi.fetchNow(),
    onSuccess: () => { setMsg('Queued: every feed is fetched and re-checked within a minute.'); qc.invalidateQueries({ queryKey: ['advisory-automation'] }); },
    onError: (e: unknown) => setMsg((e as { response?: { data?: { detail?: string } } })?.response?.data?.detail ?? 'Could not queue the fetch.'),
  });

  if (isError) return null;
  if (!data) return <div className="cw-card px-3 py-2 text-xs cw-text-muted">Loading automatic updates…</div>;

  const lastFetch = data.sources.map((s) => s.last_run?.started_at).filter(Boolean).sort().pop() ?? null;
  const on = data.sources.filter((s) => s.enabled).length;
  const queued = !!data.run_requested_at;
  return (
    <div className="cw-card flex flex-wrap items-center gap-x-4 gap-y-1.5 px-3 py-2 text-xs cw-text-default" data-adv-automation={data.enabled ? 'on' : 'off'}>
      <span className="flex items-center gap-1.5 font-semibold">
        <span className={`h-2 w-2 rounded-full ${data.enabled ? 'bg-green-500' : 'bg-slate-400'}`} />
        {data.enabled ? 'Automatic updates on' : 'Automatic updates off'}
      </span>
      {data.enabled && (
        <>
          <span title={`${on} of ${data.sources.length} feeds are fetched automatically`}>
            Last fetch <b>{ago(lastFetch)}</b>
            {data.today.failed > 0 && (
              <button onClick={() => setLogOpen(true)} className="ml-1 font-semibold text-amber-700 underline decoration-dotted">
                ({data.today.failed} failed today)
              </button>
            )}
          </span>
          <span>Next re-check <b>{queued ? 'within a minute' : until(data.recheck.next_at)}</b></span>
        </>
      )}
      <span>New today <AdvCount ids={data.today.new_ids} label="Advisories fetched today" /></span>
      <span>Affecting our assets <AdvCount ids={data.affected_ids} label="Advisories affecting our assets" tone="text-red-600" /></span>
      <span title="The product is installed at an affected version, but no scan finding for the CVE yet">
        Possibly affected <AdvCount ids={data.possible_ids} label="Advisories possibly affecting our assets" tone="text-amber-700" />
      </span>
      <span title="Uploaded or scraped PDFs: a person confirms the CVEs before they are matched">
        Waiting for your review <AdvCount ids={data.pending_ids} label="Advisories waiting for review" />
      </span>
      <span className="ml-auto flex items-center gap-2">
        {msg && <span role="status" className="text-[11px] cw-text-muted">{msg}</span>}
        {data.enabled && (
          <button onClick={() => fetchNow.mutate()} disabled={fetchNow.isPending || queued}
            className="btn-secondary flex items-center gap-1.5 px-2.5 py-1 text-xs disabled:opacity-60" data-action="fetch-now">
            {fetchNow.isPending || queued ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
            {queued ? 'Queued' : 'Fetch now'}
          </button>
        )}
        <button onClick={() => setLogOpen(true)} className="btn-secondary flex items-center gap-1.5 px-2.5 py-1 text-xs" data-action="run-log">
          <ScrollText size={13} /> Run log
        </button>
        <Link href="/admin/advisory-automation" className="flex items-center gap-1 text-[11px] font-medium text-[var(--color-primary)] hover:underline">
          <Settings size={12} /> Settings
        </Link>
      </span>
      {logOpen && <RunLog onClose={() => setLogOpen(false)} />}
    </div>
  );
}

function RunLog({ onClose }: { onClose: () => void }) {
  const { data, isLoading } = useQuery({
    queryKey: ['advisory-automation-runs'],
    queryFn: async () => (await advisoriesApi.automationRuns({ limit: 200 })).data as { runs: AutoRun[]; total: number },
    refetchInterval: 30_000,
  });
  const runs = data?.runs ?? [];
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" onClick={onClose} />
      <div className="relative flex max-h-[85vh] w-full max-w-4xl flex-col overflow-hidden rounded-xl bg-[var(--color-surface)] shadow-xl" data-run-log>
        <div className="flex items-center justify-between !bg-primary-700 px-5 py-3 !text-white">
          <h2 className="text-base font-bold !text-white">Automatic updates: run log</h2>
          <button onClick={onClose} className="rounded p-1 hover:bg-white/20" aria-label="Close"><X size={18} /></button>
        </div>
        <p className="border-b border-[var(--color-border)] px-5 py-2 text-[11px] cw-text-muted">
          Each feed fetch, each PDF scrape and each re-check of the advisories against your assets, newest first (last 30 days).
          {data ? ` Showing ${runs.length} of ${data.total}.` : ''}
        </p>
        <div className="flex-1 overflow-y-auto">
          {isLoading ? (
            <div className="flex justify-center py-10"><Loader2 className="animate-spin cw-text-muted" /></div>
          ) : runs.length === 0 ? (
            <p className="px-5 py-10 text-center text-xs cw-text-muted">Nothing has run yet. The first fetch starts within a minute of switching automatic updates on.</p>
          ) : (
            <table className="w-full text-xs">
              <thead className="sticky top-0">
                <tr className="text-left text-[11px] uppercase tracking-wide">
                  {['When', 'What', 'Why', 'Result', 'New', 'Affecting assets'].map((h) => (
                    <th key={h} className="px-3 py-2 font-bold !bg-primary-700 !text-white">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id} className="border-t border-[var(--color-border)]" data-run={r.kind}>
                    <td className="whitespace-nowrap px-3 py-1.5 cw-text-muted" title={r.started_at ?? ''}>{ago(r.started_at)}</td>
                    <td className="px-3 py-1.5 font-medium">{r.kind === 'recheck' ? 'Re-check against assets' : r.source_name}</td>
                    <td className="px-3 py-1.5 cw-text-muted">{triggerText(r.trigger)}</td>
                    <td className="px-3 py-1.5" title={r.ok ? r.error ?? '' : ''}>
                      {r.ok === null ? <span className="cw-text-muted">running…</span>
                        : r.ok ? (r.kind === 'scrape' ? `${r.fetched} PDFs read, ${r.created} new (waiting for review)`
                          : r.kind === 'fetch' ? `${r.fetched} read, ${r.updated} changed` : `${r.fetched} advisories checked, ${r.updated} changed`)
                          : <span className="text-amber-700" title={r.error ?? ''}>Failed: {r.error}</span>}
                    </td>
                    <td className="px-3 py-1.5">{r.kind !== 'recheck' ? <AdvCount ids={r.advisory_ids} label={r.kind === 'scrape' ? `New PDFs from ${r.source_name}, waiting for review` : `New from ${r.source_name}`} /> : ''}</td>
                    <td className="px-3 py-1.5">
                      {r.kind === 'recheck' && r.ok ? (
                        <>{r.affected}{r.newly_affected.length > 0 && <> · newly <AdvCount ids={r.newly_affected} label="Advisories newly affecting our assets" tone="text-red-600" /></>}</>
                      ) : ''}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
