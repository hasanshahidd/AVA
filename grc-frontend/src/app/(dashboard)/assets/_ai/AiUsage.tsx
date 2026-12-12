'use client';

/**
 * "AI usage on this host": what an AI program on the host (Claude Code, Codex, ...) was used for, read off its own
 * session files by the CAIVA agent (every 5 minutes) or by the agentless scan (each scan / rescan). A progress bar
 * shows the history still being read; sessions appear as each part is stored. GET /ai-observability/local-usage.
 */
import { useRef, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { FolderOpen, GitBranch, Loader2, MessagesSquare } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import { getLocalUsage, QK, type LocalUsage } from '../../ai/observability/_api';
import { compact, Metric, ms, Sec, usd } from './AiActivity';
import { fmtWhen, type AiItem } from './aiApi';

const MUTED = 'text-[#94A3B8]';
const LINK = 'text-[#005B96] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
const SHOWN = 12;
const gb = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(0)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);
const lastPart = (p?: string | null) => (p ? p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p : null);
const BY = { agent: 'the CAIVA agent on this host (every 5 minutes)', agentless: 'the agentless scan (each scan and rescan)' } as const;

type Program = LocalUsage['programs'][number];

function SyncBar({ p }: { p: Program }) {
  const { done, total, percent, files } = p.sync;
  if (!total || percent == null || percent >= 100) return null;
  return (
    <div className="flex flex-col gap-1" data-ai-usage-sync={percent}>
      <div className="flex items-baseline justify-between gap-2 text-[11.5px]">
        <span className="flex items-center gap-1.5 font-semibold text-[#334155]"><Loader2 className="h-3.5 w-3.5 animate-spin text-[#005B96]" aria-hidden />Reading the history</span>
        <span className="tabular-nums text-[#475569]">{percent.toFixed(percent < 10 ? 1 : 0)}%</span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-[#EEF1F4]" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)}
        aria-label={`History read: ${Math.round(percent)}%`}>
        <div className="h-full rounded-full bg-[#005B96] transition-[width] duration-700" style={{ width: `${Math.max(2, percent)}%` }} />
      </div>
      <p className={`m-0 text-[11px] ${MUTED}`}>{gb(done)} of {gb(total)} in {files ?? 0} session file{files === 1 ? '' : 's'}, newest first. What is read shows below as it is stored.</p>
    </div>
  );
}

function ProgramBlock({ p, single }: { p: Program; single: boolean }) {
  const [all, setAll] = useState(false);
  const t = p.totals;
  const rows = all ? p.sessions : p.sessions.slice(0, SHOWN);
  return (
    <div className="flex flex-col gap-2" data-ai-usage={p.key}>
      {!single && <h4 className="m-0 text-[12.5px] font-bold text-[#0F172A]">{p.name}</h4>}
      <SyncBar p={p} />
      <div className="grid gap-1.5" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(92px, 1fr))' }}>
        <Metric label="Sessions" value={compact(t.sessions)} tip={`${t.live} active in the last 10 minutes`} />
        <Metric label="Prompts" value={compact(t.turns)} tip="Messages the user typed" />
        <Metric label="Tokens in" value={compact(t.tokens_in + t.cache_read)} tip={`${compact(t.tokens_in)} new + ${compact(t.cache_read)} read from the prompt cache`} />
        <Metric label="Tokens out" value={compact(t.tokens_out)} tip="Tokens the AI wrote" />
        <Metric label="Cost" value={usd(t.cost_usd)} tip="At the vendor's list price (a subscription may cost the company less)" />
        <Metric label="Answer time" value={ms(t.median_turn_ms)} tip="Median time from a prompt to the AI's last step" />
        <Metric label="First reply" value={ms(t.median_first_token_ms)} tip="Median time from a prompt to the AI's first answer" />
      </div>
      <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[11.5px]">
        {p.users.length > 0 && <><dt className="text-[#64748B]">Used by</dt><dd className="m-0 font-semibold text-[#0F172A]">{p.users.join(', ')}</dd></>}
        {p.models.length > 0 && <><dt className="text-[#64748B]">Models</dt><dd className="m-0 font-mono text-[#334155]" style={{ overflowWrap: 'anywhere' }}>{p.models.join(', ')}</dd></>}
        {p.folders.length > 0 && <><dt className="text-[#64748B]">Stored in</dt><dd className="m-0 font-mono text-[#334155]" style={{ overflowWrap: 'anywhere' }}>{p.folders.join(' · ')}</dd></>}
        {t.last_activity && <><dt className="text-[#64748B]">Last used</dt><dd className="m-0 text-[#334155]">{fmtWhen(t.last_activity)}</dd></>}
      </dl>
      {p.sessions.length > 0 ? (
        <ul className="m-0 flex list-none flex-col p-0" aria-label={`${p.name} sessions`}>
          {rows.map((s) => (
            <li key={s.id} className="border-b border-[#F4F6F8] last:border-b-0">
              <Link href={`/ai/observability/sessions/${s.id}`} className="flex flex-col gap-0.5 rounded-[6px] px-1 py-1.5 hover:bg-[#F8FAFC] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]"
                data-ai-usage-session={s.id} title={s.file_path ?? undefined}>
                <span className="flex items-center justify-between gap-2 text-[12px]">
                  <span className="flex min-w-0 items-center gap-1.5">
                    {s.live ? <span className="h-2 w-2 shrink-0 rounded-full bg-[#1F9D63]" title="Active in the last 10 minutes" aria-label="Live" />
                      : <MessagesSquare className="h-3.5 w-3.5 shrink-0 text-[#94A3B8]" aria-hidden />}
                    <span className="truncate font-semibold text-[#005B96]">{lastPart(s.project) ?? 'Session'}</span>
                    {s.git_branch && <span className="flex shrink-0 items-center gap-0.5 font-mono text-[10.5px] text-[#64748B]"><GitBranch className="h-3 w-3" aria-hidden />{s.git_branch}</span>}
                  </span>
                  <span className="shrink-0 tabular-nums text-[#475569]">{usd(s.cost_usd)}</span>
                </span>
                <span className="flex flex-wrap items-center gap-x-2.5 text-[11px] text-[#64748B]">
                  <span>{fmtWhen(s.last_activity)}</span>
                  {s.user && <span>{s.user}</span>}
                  <span className="tabular-nums">{s.turns} prompt{s.turns === 1 ? '' : 's'}</span>
                  <span className="tabular-nums">{compact(s.tokens_out)} tokens out</span>
                  {s.files_touched > 0 && <span className="tabular-nums">{s.files_touched} file{s.files_touched === 1 ? '' : 's'}</span>}
                  {s.commands_run > 0 && <span className="tabular-nums">{s.commands_run} command{s.commands_run === 1 ? '' : 's'}</span>}
                  {s.errors > 0 && <span className="font-semibold text-[#B23A3A]" title="Prompts in which a step failed (a tool error, a stopped answer)">{s.errors} with errors</span>}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      ) : <p className={`m-0 text-[12px] ${MUTED}`}>No sessions stored yet.</p>}
      {p.sessions.length > SHOWN && (
        <button type="button" onClick={() => setAll((v) => !v)} className={`w-fit cursor-pointer border-0 bg-transparent p-0 text-[11.5px] font-semibold ${LINK}`}>
          {all ? 'Show fewer' : `Show all ${p.sessions.length} recent sessions`}
        </button>
      )}
    </div>
  );
}

export function AiUsageSection({ r }: { r: AiItem }) {
  const { hasPermission } = usePermissions();
  const canView = hasPermission('assets:ai_governance:view');
  const hostId = r.host_asset_id;
  const stall = useRef({ done: -1, polls: 0 });   // reading that has not moved for 30 s polls at the normal pace
  const q = useQuery({
    queryKey: QK.localUsage(hostId, r.key), queryFn: () => getLocalUsage(hostId, r.key), enabled: canView && !!hostId,
    // while the history is being read, refresh often so each stored part shows; then keep the live badges fresh
    refetchInterval: (query) => {
      const progs = query.state.data?.programs ?? [];
      if (!progs.some((p) => (p.sync.percent ?? 100) < 100)) return 60_000;
      const done = progs.reduce((n, p) => n + p.sync.done, 0);
      stall.current = done === stall.current.done ? { done, polls: stall.current.polls + 1 } : { done, polls: 0 };
      return stall.current.polls >= 6 ? 60_000 : 5_000;
    },
  });
  if (!canView || !hostId) return null;
  if (q.isLoading) return <Sec title="AI usage on this host" k="usage"><Loader2 className="h-3.5 w-3.5 animate-spin text-[#94A3B8]" aria-label="Loading AI usage" /></Sec>;
  if (q.isError || !q.data) {
    return (
      <Sec title="AI usage on this host" k="usage">
        <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">AI usage could not be loaded.{' '}
          <button type="button" onClick={() => q.refetch()} className={`cursor-pointer border-0 bg-transparent p-0 font-semibold ${LINK}`}>Try again</button></p>
      </Sec>
    );
  }
  const progs = q.data.programs;
  if (!progs.length) return null;          // a program whose history CAIVA does not read (yet)
  const p0 = progs[0];
  return (
    <Sec title="AI usage on this host" k="usage"
      tip="Read off the program's own session files on this host: each session, prompt, answer, tool call, token, cost and timing.">
      <p className={`m-0 mb-2 flex flex-wrap items-center gap-1 text-[11.5px] text-[#64748B]`}>
        <FolderOpen className="h-3.5 w-3.5" aria-hidden />
        Read by {p0.sync.origin ? BY[p0.sync.origin] : 'CAIVA'}{p0.sync.at ? `, last ${fmtWhen(p0.sync.at)}` : ''}.
      </p>
      <div className="flex flex-col gap-3">{progs.map((p) => <ProgramBlock key={p.key} p={p} single={progs.length === 1} />)}</div>
    </Sec>
  );
}
