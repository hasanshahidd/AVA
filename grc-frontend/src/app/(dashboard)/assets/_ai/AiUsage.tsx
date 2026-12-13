'use client';

/**
 * "AI usage on this host": what the AI programs on the host (Claude Code, Codex, Copilot Chat, ...) were used for over
 * a chosen time range, read off their own session files by the CAIVA agent (every 5 minutes) or by the agentless scan
 * (each scan / rescan). App and user chips filter; the sessions are a paged table, each opening its conversation.
 * While a program's history is still being read (the last 24 hours first), a progress line per program shows, a line
 * under the range says how complete the shown range is, and the numbers refresh every 5 s.
 * GET /ai-observability/local-usage.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, ExternalLink, FolderOpen, GitBranch, Loader2 } from 'lucide-react';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { usePermissions } from '@/hooks/usePermissions';
import { getLocalUsage, QK, type LocalUsage, type LocalUsageSession } from '../../ai/observability/_api';
import { CustomRange, rangeWords, shortWhen } from '../../ai/observability/_ui';
import { OlderDays } from '../../ai/observability/_older';
import { gb, pctText, rangePct, shortDay, syncReading } from '../../ai/observability/_reading';
import { compact, Metric, ms, usd } from './AiActivity';
import { AiNetUsage, netServiceOf } from './AiNetUsage';
import type { AiItem } from './aiApi';

const MUTED = 'text-[#94A3B8]';
const FOCUS = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
const LINK = `text-[#005B96] hover:underline ${FOCUS}`;
const PAGE = 25;
const DAY = 86_400_000;
const RULE_HITS_HELP = 'Prompts, answers or tool steps that broke an AI rule, e.g. a password or personal data sent to the AI. Masked and raised as a finding.';
const BY = { agent: 'the CAIVA agent on this host, every 5 minutes', agentless: 'the agentless scan, at each scan and rescan' } as const;
const lastPart = (p?: string | null) => (p ? p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p : null);

type Preset = 'today' | '24h' | '2d' | '3d' | '7d' | '14d' | '30d' | '60d' | '90d' | 'custom';
// l: the chip (short, so the chips and Custom dates fit one row in the drawer); t: said in full on hover
const PRESETS: { v: Preset; l: string; t: string }[] = [{ v: 'today', l: 'Today', t: 'Today' }, { v: '24h', l: '24 h', t: 'Last 24 hours' },
  { v: '2d', l: '2 d', t: 'Last 2 days' }, { v: '3d', l: '3 d', t: 'Last 3 days' }, { v: '7d', l: '7 d', t: 'Last 7 days' },
  { v: '14d', l: '14 d', t: 'Last 14 days' }, { v: '30d', l: '30 d', t: 'Last 30 days' }, { v: '60d', l: '2 mo', t: 'Last 2 months' },
  { v: '90d', l: '3 mo', t: 'Last 3 months' }, { v: 'custom', l: 'Custom', t: 'Custom dates' }];
const DAYS: Record<string, number> = { '24h': 1, '2d': 2, '3d': 3, '7d': 7, '14d': 14, '30d': 30, '60d': 60, '90d': 90 };
// the default: the agent reads the last 24 hours of a program's history first, so this range fills in soonest
const DEFAULT_PRESET: Preset = '24h';
const presetSince = (p: Preset) => (p === 'today' ? new Date(new Date().setHours(0, 0, 0, 0)) : new Date(Date.now() - (DAYS[p] ?? 1) * DAY)).toISOString();
const OBS_DAYS: [number, string][] = [[1, '24h'], [2, '2d'], [3, '3d'], [7, '7d'], [14, '14d'], [30, '30d'], [60, '60d'], [90, '90d']];
/** AI Observability's range covering this one (it has fixed ranges back from now). */
const obsRange = (r: Range) => {
  const days = r.preset in DAYS ? DAYS[r.preset] : r.since ? (Date.now() - new Date(r.since).getTime()) / DAY : 1;
  return (OBS_DAYS.find(([d]) => d >= days - 0.01) ?? OBS_DAYS[OBS_DAYS.length - 1])[1];
};
const readingNow = (p: Program) => syncReading(p.sync);
type Range = { preset: Preset; since?: string; until?: string };

type Program = LocalUsage['programs'][number];

function Chip({ on, onClick, children, title }: { on: boolean; onClick: () => void; children: ReactNode; title?: string }) {
  return (
    <button type="button" aria-pressed={on} onClick={onClick} title={title}
      className={`inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-full border px-2.5 py-[2px] text-[11.5px] font-semibold ${FOCUS} ${
        on ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#D5DBE3] bg-white text-[#334155] hover:bg-[#F1F4F6]'}`}>
      {children}
    </button>
  );
}

function RangeControl({ r, set }: { r: Range; set: (r: Range) => void }) {
  return (
    <div className="flex flex-nowrap items-center gap-1.5 overflow-x-auto">
      <div role="group" aria-label="Time range" className="inline-flex shrink-0 rounded-[7px] border border-[#D5DBE3] p-[2px]">
        {PRESETS.filter((p) => p.v !== 'custom').map((p) => (
          <button key={p.v} type="button" aria-pressed={r.preset === p.v} title={p.t} aria-label={p.t}
            onClick={() => set({ preset: p.v, since: presetSince(p.v) })}
            className={`cursor-pointer rounded-[5px] border-0 px-2 py-[1px] text-[11.5px] font-semibold ${FOCUS} ${
              r.preset === p.v ? 'bg-[#005B96] text-white' : 'bg-transparent text-[#334155] hover:bg-[#F1F4F6]'}`}>
            {p.l}
          </button>
        ))}
      </div>
      <CustomRange since={r.preset === 'custom' ? r.since : undefined} until={r.preset === 'custom' ? r.until : undefined} active={r.preset === 'custom'}
        onApply={(since, until) => set(since ? { preset: 'custom', since, until } : { preset: DEFAULT_PRESET, since: presetSince(DEFAULT_PRESET) })} />
    </div>
  );
}

/** One line per program whose history is still being read. */
function SyncLine({ p }: { p: Program }) {
  const { done, total, percent, files, ahead, range } = p.sync;
  if (ahead != null) {                    // agents >= 1.4.4: the last 24 h, then only the older days a user picked
    if (!readingNow(p)) return null;
    const rp = rangePct(p.sync);
    return (
      <p className="m-0 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-[#475569]" data-ai-usage-sync={rp ?? 0}>
        <Loader2 className="h-3.5 w-3.5 animate-spin text-[#005B96]" aria-hidden />
        <b className="font-semibold text-[#0F172A]">{p.name}</b>
        {ahead < 1e6 ? <b className="font-semibold text-[#047857]">last 24 h: up to date</b> : <b className="font-semibold text-[#005B96]">last 24 h: still copying, {gb(ahead)} to go</b>}
        {range && (range.left == null || range.left > 0) && (
          <>
            <span className={MUTED}>· older days back to {shortDay(range.since)} (asked):</span>
            {rp == null ? <span className={MUTED}>waiting for the PC to say how much there is</span> : (
              <>
                <span className="h-1.5 w-[72px] overflow-hidden rounded-full bg-[#EEF1F4]" role="progressbar" aria-valuemin={0} aria-valuemax={100}
                  aria-valuenow={Math.round(rp)} aria-label={`${p.name} since ${shortDay(range.since)}: ${Math.round(rp)}% read`}>
                  <span className="block h-full rounded-full bg-[#005B96] transition-[width] duration-700" style={{ width: `${Math.max(3, rp)}%` }} />
                </span>
                <span className="tabular-nums">{pctText(rp)} ({gb((range.total ?? 0) - (range.left ?? 0))} of {gb(range.total ?? 0)})</span>
              </>
            )}
          </>
        )}
      </p>
    );
  }
  if (!total || percent == null || percent >= 100) return null;
  return (
    <p className="m-0 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-[#475569]" data-ai-usage-sync={percent}>
      <Loader2 className="h-3.5 w-3.5 animate-spin text-[#005B96]" aria-hidden />
      <span><b className="font-semibold text-[#0F172A]">{p.name}</b> {percent.toFixed(percent < 10 ? 1 : 0)}%</span>
      <span className="h-1.5 w-[72px] overflow-hidden rounded-full bg-[#EEF1F4]" role="progressbar" aria-valuemin={0} aria-valuemax={100}
        aria-valuenow={Math.round(percent)} aria-label={`${p.name} history read: ${Math.round(percent)}%`}>
        <span className="block h-full rounded-full bg-[#005B96] transition-[width] duration-700" style={{ width: `${Math.max(3, percent)}%` }} />
      </span>
      <span className={MUTED}>({gb(done)} of {gb(total)} in {files ?? 0} session file{files === 1 ? '' : 's'}) · the last 24 hours are read first</span>
    </p>
  );
}

/** Under the range: which days are shown and how much of each program's history has been read. */
function Coverage({ d, progs, custom }: { d: LocalUsage; progs: Program[]; custom: boolean }) {
  const reading = progs.filter(readingNow);
  const shown = `Sessions from ${rangeWords(d.range.since, custom ? d.range.until : null)}`;
  return (
    <p className="m-0 text-[11.5px] text-[#475569]" data-ai-usage-coverage={reading.length ? 'reading' : 'read'}>
      {reading.length
        ? `${shown}. Still reading ${reading.map((p) => p.name).join(', ')}: the last 24 hours on their own; older days only when someone asks for them.`
        : progs.some((p) => p.sync.total) ? `${shown} · everything in this range is read` : `${shown} · history not read yet`}
    </p>
  );
}

function SessionsTable({ rows, showApp, range }: { rows: LocalUsageSession[]; showApp: boolean; range: string }) {
  const router = useRouter();
  const TH = 'px-1.5 text-[10px] font-semibold uppercase tracking-[.04em] text-[#64748B]';
  const NUM = 'px-1.5 text-right tabular-nums';
  return (
    <table className="w-full table-fixed border-collapse text-[12px] [&_td]:!py-[5px] [&_th]:!py-[5px]" data-ai-usage-sessions>
      <colgroup>
        <col />{showApp && <col style={{ width: 96 }} />}<col style={{ width: 122 }} /><col style={{ width: 58 }} /><col style={{ width: 70 }} />
        <col style={{ width: 64 }} /><col style={{ width: 52 }} />
      </colgroup>
      <thead>
        <tr className="border-b border-[#E2E5EC]">
          <th scope="col" className={`${TH} text-left`}>Project</th>
          {showApp && <th scope="col" className={`${TH} text-left`}>App</th>}
          <th scope="col" className={`${TH} text-left`} title="When the session started and when it was last active, in your local time">Started / last</th>
          <th scope="col" className={`${TH} text-right`} title="Messages the user typed">Prompts</th>
          <th scope="col" className={`${TH} text-right`} title="Tokens the AI wrote">Tokens out</th>
          <th scope="col" className={`${TH} text-right`} title="At the vendor's list price (a subscription may cost the company less)">Cost</th>
          <th scope="col" className={`${TH} text-right`} title={RULE_HITS_HELP}>Rule hits</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((s) => {
          const href = `/ai/observability/sessions/${s.id}${range}`;
          const folder = lastPart(s.project);
          const name = s.title || folder || 'Session';   // the chat's own name; the folder it worked in goes underneath
          return (
            <tr key={s.id} className="cursor-pointer border-b border-[#F1F3F7] align-top last:border-b-0 hover:bg-[#F8FAFC]" onClick={() => router.push(href)} data-ai-usage-session={s.id}>
              <td className="min-w-0 px-1.5">
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className={`h-2 w-2 shrink-0 rounded-full ${s.live ? 'bg-[#1F9D63]' : 'bg-[#CBD5E1]'}`}
                    title={s.live ? 'Active in the last 10 minutes' : 'Not active in the last 10 minutes'} aria-label={s.live ? 'Live' : undefined} aria-hidden={!s.live} />
                  <Link href={href} onClick={(e) => e.stopPropagation()} className={`truncate font-semibold ${LINK}`}
                    title={[s.project, s.user && `user ${s.user}`, s.file_path].filter(Boolean).join('\n')}>{name}</Link>
                </span>
                {s.title && folder && (
                  <span className="ml-3.5 flex min-w-0 items-center gap-0.5 text-[10.5px] text-[#64748B]" title={[s.project, s.git_branch && `Git branch ${s.git_branch}`].filter(Boolean).join('\n')}>
                    <FolderOpen className="h-3 w-3 shrink-0" aria-hidden /><span className="truncate">{folder}</span>
                  </span>
                )}
                {!s.title && s.git_branch && (
                  <span className="ml-3.5 flex min-w-0 items-center gap-0.5 font-mono text-[10.5px] text-[#64748B]" title={`Git branch ${s.git_branch}`}>
                    <GitBranch className="h-3 w-3 shrink-0" aria-hidden /><span className="truncate">{s.git_branch}</span>
                  </span>
                )}
              </td>
              {showApp && <td className="truncate px-1.5 text-[#334155]" title={s.app_name}><span className="flex min-w-0 items-center gap-1.5"><BrandLogo kind="ai" id={s.app} name={s.app_name} size={16} decorative /><span className="truncate">{s.app_name}</span></span></td>}
              <td className="px-1.5 text-[#475569]">
                <span className="block truncate">{shortWhen(s.started_at)}</span>
                {s.last_activity && <span className="block truncate text-[10.5px] text-[#64748B]" title="The last prompt or answer read from this session">last {shortWhen(s.last_activity)}</span>}
              </td>
              <td className={NUM}>{s.turns.toLocaleString()}</td>
              <td className={NUM} title={`${s.tokens_out.toLocaleString()} out · ${s.tokens_in.toLocaleString()} in · ${s.cache_read.toLocaleString()} cached`}>{compact(s.tokens_out)}</td>
              <td className={NUM}>{usd(s.cost_usd)}</td>
              <td className={`${NUM} ${s.rule_hits ? 'font-semibold text-[#B23A3A]' : 'text-[#94A3B8]'}`}>{s.rule_hits || '—'}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** The usage of one host's AI programs; aiKey preselects one app (the AI item the drawer is for). */
export function AiUsage({ hostId, aiKey }: { hostId: number; aiKey?: string }) {
  const [range, setRangeState] = useState<Range>(() => ({ preset: DEFAULT_PRESET, since: presetSince(DEFAULT_PRESET) }));
  const [app, setAppState] = useState<string | undefined>(aiKey);
  const [user, setUserState] = useState<string | undefined>();
  const [offset, setOffset] = useState(0);
  const setRange = (r: Range) => { setRangeState(r); setOffset(0); };
  const setApp = (k?: string) => { setAppState(k); setUserState(undefined); setOffset(0); };
  const setUser = (u?: string) => { setUserState(u); setOffset(0); };
  const params = { key: app, since: range.since, until: range.until, host_user: user, offset, limit: PAGE };
  const stall = useRef({ done: -1, polls: 0 });   // reading that has not moved for 30 s polls at the normal pace
  const q = useQuery({
    queryKey: QK.localUsage(hostId, params), queryFn: () => getLocalUsage(hostId, params), placeholderData: keepPreviousData,
    // while the history is being read, refresh often so each stored part shows; then keep the live badges fresh
    refetchInterval: (query) => {
      const progs = query.state.data?.programs ?? [];
      if (!progs.some(readingNow)) return 60_000;
      const done = progs.reduce((n, p) => n + p.sync.done + (p.sync.range?.left ?? 0) + (p.sync.ahead ?? 0), 0);
      stall.current = done === stall.current.done ? { done, polls: stall.current.polls + 1 } : { done, polls: 0 };
      return stall.current.polls >= 6 ? 60_000 : 5_000;
    },
  });
  const d = q.data;
  // the drawer passes its AI item's catalogue key ("claude"); a program matches by its own key or its AI item's
  const isApp = (p: { key: string; catalogue?: string | null }) => !!app && (p.key === app || p.catalogue === app);
  // an app's drawer shows that app only; an app with no history of its own here (e.g. Claude desktop keeps its chats
  // online; its Code tab writes Claude Code sessions) shows the PC's sessions instead, never only the network
  const own = (d?.programs ?? []).filter((p) => !aiKey || p.key === aiKey || p.catalogue === aiKey);
  const borrowed = !!aiKey && !!d && !own.length && d.programs.length > 0;
  useEffect(() => { if (borrowed) setApp(undefined); }, [borrowed]);  // eslint-disable-line react-hooks/exhaustive-deps
  const progs = borrowed ? d.programs : own;
  if (d && !progs.length) {                        // no history CAIVA reads for it here: only the network watch (if any)
    if (aiKey && !netServiceOf(aiKey)) return (
      <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="usage" data-ai-usage-no-history>
        <p className="m-0 text-[12px] text-[#64748B]">This app keeps no chat history on this PC that CAIVA can read, and it runs locally (no AI service on the network to watch).</p>
      </section>);
    return <AiNetUsage hostId={hostId} since={range.since} until={range.until} service={netServiceOf(aiKey)} header={
      <div className="mb-2 flex flex-col gap-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="m-0 text-[10.5px] font-bold uppercase tracking-[.06em] text-[#64748B]">AI services used (network)</h3>
          <RangeControl r={range} set={setRange} />
        </div>
        {aiKey && <p className="m-0 text-[11.5px] text-[#64748B]" data-ai-usage-no-history>
          This app keeps no chat history on this PC that CAIVA can read, so only what it sent over the network shows here.</p>}
      </div>} />;
  }

  const shown = progs.find(isApp) ?? [...progs].sort((a, b) => (b.sync.at ?? '').localeCompare(a.sync.at ?? ''))[0];
  const t = d?.totals;
  const allCount = progs.reduce((n, p) => n + p.totals.sessions, 0);
  // the session page opens on the same time range; a preset's end is "now", so only a custom end is passed on
  const link = d ? `?from=${encodeURIComponent(d.range.since)}${range.preset === 'custom' && range.until ? `&to=${encodeURIComponent(d.range.until)}` : ''}` : '';
  const first = d ? d.offset + 1 : 0;
  const last = d ? d.offset + d.sessions.length : 0;

  return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="usage" aria-label="AI usage on this host">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 className="m-0 text-[10.5px] font-bold uppercase tracking-[.06em] text-[#64748B]"
          title="Read off each AI program's own session files on this host: every session, prompt, answer, tool call, token, cost and timing.">
          AI usage on this host
        </h3>
        <span className="flex flex-wrap items-center gap-2">
          <RangeControl r={range} set={setRange} />
          {/* the full sessions list (search, rule hits, cost) for this app, or for all of them */}
          <Link href={`/ai/observability?tab=sessions&range=${obsRange(range)}&host=${hostId}${app && shown && isApp(shown) ? `&source=${shown.source_id}` : ''}`}
            className={`inline-flex items-center gap-1 text-[11.5px] font-semibold ${LINK}`} data-ai-usage-open-obs>
            Open in AI Observability <ExternalLink className="h-3 w-3" aria-hidden />
          </Link>
        </span>
      </div>

      {q.isLoading ? (
        <p role="status" className="m-0 flex items-center gap-1.5 text-[12px] text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />Loading AI usage…</p>
      ) : q.isError || !d ? (
        <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">AI usage could not be loaded.{' '}
          <button type="button" onClick={() => q.refetch()} className={`cursor-pointer border-0 bg-transparent p-0 font-semibold ${LINK}`}>Try again</button></p>
      ) : (
        <div className={`flex flex-col gap-2 transition-opacity ${q.isPlaceholderData ? 'opacity-60' : ''}`} aria-busy={q.isFetching}>
          {borrowed && <p className="m-0 rounded-[8px] bg-[#F1F5F9] px-2.5 py-1.5 text-[11.5px] text-[#475569]" data-ai-usage-borrowed>
            This app keeps no chat history on this PC that CAIVA can read (its chats are kept by the vendor online).
            {aiKey === 'claude' ? ' Sessions from its Code tab are listed under Claude Code.' : ''} Below: every AI session read on this PC.</p>}
          <Coverage d={d} progs={progs} custom={range.preset === 'custom'} />
          <OlderDays since={range.since} hostId={hostId} targets={progs.map((p) => ({ app: p.name, host: 'this PC', hostId, sync: p.sync }))} />
          {progs.length > 1 && <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="App">
            <Chip on={!app} onClick={() => setApp(undefined)} title="All AI programs on this host">All apps {allCount.toLocaleString()}</Chip>
            {progs.map((p) => (
              <Chip key={p.key} on={isApp(p)} onClick={() => setApp(p.key)}><BrandLogo kind="ai" id={p.key} name={p.name} size={14} decorative />{p.name} <span className="tabular-nums opacity-80">{p.totals.sessions.toLocaleString()}</span></Chip>
            ))}
          </div>}
          {d.users.length > 1 ? (
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="User">
              <span className="text-[11px] font-semibold text-[#64748B]">User</span>
              <Chip on={!user} onClick={() => setUser(undefined)}>Everyone</Chip>
              {d.users.map((u) => <Chip key={u} on={user === u} onClick={() => setUser(u)} title="The account on the host whose files hold the session">{u}</Chip>)}
            </div>
          ) : d.users.length === 1 && <p className="m-0 text-[11.5px] text-[#64748B]">Used by <b className="font-semibold text-[#0F172A]">{d.users[0]}</b></p>}

          {progs.map((p) => <SyncLine key={p.key} p={p} />)}
          {shown && (
            <p className="m-0 flex flex-wrap items-center gap-1 text-[11.5px] text-[#64748B]">
              <FolderOpen className="h-3.5 w-3.5" aria-hidden />
              Read by {shown.sync.origin ? BY[shown.sync.origin] : 'CAIVA'}{shown.sync.at ? ` · last read ${shortWhen(shown.sync.at)}` : ''}
              {d.folders.length > 0 && <span className="min-w-0 truncate font-mono text-[10.5px]" title={d.folders.join('\n')}>· {d.folders.join(' · ')}</span>}
            </p>
          )}

          {t && (
            <div className="grid gap-1.5" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(92px, 1fr))' }} data-ai-usage-metrics>
              <Metric label="Sessions" value={compact(t.sessions)} tip={`${t.live} active in the last 10 minutes`} />
              <Metric label="Prompts" value={compact(t.turns)} tip={`Messages the user typed. Median answer ${ms(t.median_turn_ms)}, first reply ${ms(t.median_first_token_ms)}`} />
              <Metric label="Active time" value={ms(t.active_ms)} tip="Time the AI was busy answering; pauses over 15 minutes are not counted" />
              <Metric label="Tokens out" value={compact(t.tokens_out)}
                tip={`Tokens the AI wrote. In: ${t.tokens_in.toLocaleString()} new + ${t.cache_read.toLocaleString()} read from the prompt cache`} />
              <Metric label="Cost" value={usd(t.cost_usd)} tip="At the vendor's list price (a subscription may cost the company less)" />
              <Metric label="Rule hits" value={compact(t.rule_hits)} bad={t.rule_hits > 0} tip={RULE_HITS_HELP} />
            </div>
          )}

          {d.sessions.length ? (
            <>
              <SessionsTable rows={d.sessions} showApp={!app && progs.length > 1} range={link} />
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-[#64748B]">
                <span className="tabular-nums">Showing {first}–{last} of {d.total_sessions.toLocaleString()} session{d.total_sessions === 1 ? '' : 's'}</span>
                {d.total_sessions > PAGE && (
                  <span className="flex gap-1">
                    <PagerButton label="Newer sessions" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}><ChevronLeft className="h-3.5 w-3.5" aria-hidden />Newer</PagerButton>
                    <PagerButton label="Older sessions" disabled={last >= d.total_sessions} onClick={() => setOffset(offset + PAGE)}>Older<ChevronRight className="h-3.5 w-3.5" aria-hidden /></PagerButton>
                  </span>
                )}
              </div>
            </>
          ) : progs.some(readingNow) ? (
            <p role="status" className="m-0 flex items-center gap-1.5 text-[12px] text-[#475569]" data-ai-usage-reading>
              <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-[#005B96]" aria-hidden />
              No sessions in this range yet: the history is still being read (the last 24 hours first). They appear here as they are read.
            </p>
          ) : (
            <p className={`m-0 text-[12px] ${MUTED}`}>
              {t?.sessions === 0 && allCount === 0 && !progs.some((p) => p.sync.total)
                ? 'Nothing read yet: the history shows here after the next agent check-in or scan.'
                : 'No sessions in this time range. Choose a longer range or another app.'}
            </p>
          )}
        </div>
      )}
      {/* web chats and desktop AI apps that keep no history: seen on the network, same time range (an app: its service) */}
      {(!aiKey || netServiceOf(aiKey)) && <AiNetUsage hostId={hostId} since={range.since} until={range.until} service={netServiceOf(aiKey)} />}
    </section>
  );
}

function PagerButton({ label, disabled, onClick, children }: { label: string; disabled: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" aria-label={label} disabled={disabled} onClick={onClick}
      className={`inline-flex cursor-pointer items-center gap-0.5 rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[1px] font-semibold text-[#334155] hover:bg-[#F1F4F6] disabled:cursor-not-allowed disabled:opacity-40 ${FOCUS}`}>
      {children}
    </button>
  );
}

/** The AI item drawer's section: the item's app preselected on its host. */
export function AiUsageSection({ r }: { r: AiItem }) {
  const { hasPermission } = usePermissions();
  if (!hasPermission('assets:ai_governance:view') || !r.host_asset_id) return null;
  return <AiUsage hostId={r.host_asset_id} aiKey={r.key} />;
}
