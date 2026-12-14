'use client';

/**
 * "AI services used (network)": which program and user on a host talked to which AI service (ChatGPT, Claude,
 * Copilot, Gemini, ...), when and for how many minutes. For the AI apps that keep no history on the PC (web chats,
 * desktop chat apps). Seen by the CAIVA agent once a minute, or by the agentless scan at scan time. No content.
 * GET /ai-observability/net-usage (one host, or every host without hostId).
 */
import { type ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Globe, Loader2 } from 'lucide-react';
import apiClient from '@/lib/api';
import { utc } from '@/lib/interactive/tokens';
import { shortWhen } from '../../ai/observability/_ui';

export type NetUsageRow = {
  host_id: number; host_name: string | null; service: string; service_name: string; user: string | null; process: string | null;
  process_path: string | null; first_seen: string | null; last_seen: string | null; minutes: number; connections: number;
  match: 'dns' | 'ip'; origin: 'agent' | 'agentless';
};
export type NetUsage = {
  range: { since: string; until: string }; has_data: boolean; total_rows: number; sample_seconds: number; rows: NetUsageRow[];
  services: { key: string; name: string; minutes: number; connections: number; users: number; hosts: number; programs: number; last_seen: string | null }[];
  /** the earliest minute kept (the watch starts with the agent and cannot look back); per host in `watch` */
  watching_since?: string | null; watch?: { host_id: number; host_name: string | null; since: string | null }[];
};
type Params = { host_id?: number; since?: string; until?: string };
const getNetUsage = async (p: Params) => (await apiClient.get<NetUsage>('/ai-observability/net-usage', { params: p })).data;

const MUTED = 'text-[#94A3B8]';
const TH = 'px-1.5 text-[10px] font-semibold uppercase tracking-[.04em] text-[#64748B]';
const NUM = 'px-1.5 text-right tabular-nums';
const MATCH_HELP = {
  dns: "Named by the PC's own DNS cache: the program looked this AI service up and connected to its address.",
  ip: 'Matched by address only (the AI service\'s address, resolved by CAIVA). Some AI services share cloud addresses with other sites, so treat it as likely, not certain.',
} as const;
const ORIGIN = {
  agent: { label: 'network, agent', tip: 'Seen by the CAIVA agent on this host, sampled every minute.' },
  agentless: { label: 'network, scan', tip: 'Seen by the agentless scan at scan time only: one sample per scan, so minutes are a floor.' },
} as const;
const t = (iso?: string | null) => utc(iso)?.getTime() ?? NaN;

/** "Watching since …" (per PC with several), and a note when the range starts before the watch did. Shows only what is known. */
function WatchSince({ d, since, perPc }: { d: NetUsage; since?: string; perPc: boolean }) {
  if (!d.watching_since) return null;
  const from = t(since);
  const before = (d.watch ?? []).filter((w) => from < t(w.since));
  const several = perPc && (d.watch?.length ?? 0) > 1;
  return (
    <div className="m-0 mb-1.5 text-[11.5px] text-[#475569]" data-ai-net-watch>
      <p className="m-0">
        Watching since <b>{shortWhen(d.watching_since)}</b>{several ? ' (the earliest PC)' : ''}. The watch starts when the CAIVA agent is installed and can&apos;t look back.
        {before.length > 0 && <> {several ? `On ${before.length} PC${before.length === 1 ? '' : 's'} the` : 'The'} watch began after the start of this range, so nothing before it is known: no data is not the same as no use.</>}
      </p>
      {several && (
        <details className="mt-0.5">
          <summary className="cursor-pointer font-semibold text-[#334155]">Watching since, per PC ({d.watch!.length})</summary>
          <ul className="m-0 list-none p-0 pt-0.5">
            {d.watch!.map((w) => (
              <li key={w.host_id} className="tabular-nums">{w.host_name ?? `#${w.host_id}`}: since {shortWhen(w.since)}
                {from < t(w.since) && <span className={MUTED}> · after this range&apos;s start</span>}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
const mins = (n: number) => (n >= 120 ? `${(n / 60).toFixed(n >= 600 ? 0 : 1)} h` : `${n} min`);

type Props = { hostId?: number; since?: string; until?: string; showHost?: boolean; header?: ReactNode; empty?: ReactNode;
  /** an AI app's drawer: only its vendor's AI service (e.g. 'anthropic' for Claude Code), from any program */
  service?: string };

/** The AI service (network) an AI app's traffic goes to, by its AI item key; undefined: none to show (a local model). */
export function netServiceOf(aiKey?: string): string | undefined {
  const k = (aiKey ?? '').toLowerCase();
  if (k.startsWith('claude') || k.startsWith('anthropic')) return 'anthropic';
  if (k.startsWith('chatgpt') || k.startsWith('codex') || k.startsWith('openai')) return 'openai';
  if (k.includes('gemini')) return 'google-gemini';
  if (k.includes('github-copilot')) return 'github-copilot';
  return undefined;
}

/** The section. `header` replaces the default heading (false: none); `empty` shows when nothing was ever seen. */
export function AiNetUsage({ hostId, since, until, showHost = false, header, empty = null, service }: Props) {
  const params: Params = { host_id: hostId, since, until };
  const q = useQuery({ queryKey: ['ai-obs', 'net-usage', params], queryFn: () => getNetUsage(params), placeholderData: keepPreviousData, refetchInterval: 60_000 });
  const d = q.data && service
    ? { ...q.data, rows: q.data.rows.filter((r) => r.service === service), services: q.data.services.filter((s) => s.key === service) }
    : q.data;
  if (d && !d.has_data) return <>{empty}</>;     // nothing ever seen here: no empty section
  return (
    <section className="border-t border-[#EEF1F4] py-2.5" data-ai-section-block="net-usage" aria-label="AI services used (network)">
      {header ?? (
        <h3 className="m-0 mb-2 flex items-center gap-1 text-[10.5px] font-bold uppercase tracking-[.06em] text-[#64748B]"
          title="Which program talked to which AI service, read from the host's network connections. No content is read.">
          <Globe className="h-3.5 w-3.5" aria-hidden />AI services used (network)
        </h3>
      )}
      <p className="m-0 mb-1.5 text-[11.5px] text-[#64748B]">
        {service ? `Connections from this PC to ${d?.services[0]?.name ?? 'this app\'s AI service'}, by program (a browser here is a web chat). Times only, no content.`
          : 'Which program on this PC connected to which AI service, and for how long. Times only, no content: web chats and apps that keep no history show here.'}
      </p>
      {d && <WatchSince d={d} since={since} perPc={showHost} />}
      {q.isLoading ? (
        <p role="status" className="m-0 flex items-center gap-1.5 text-[12px] text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />Loading AI services…</p>
      ) : q.isError || !d ? (
        <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">AI services could not be loaded.{' '}
          <button type="button" onClick={() => q.refetch()} className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] hover:underline">Try again</button></p>
      ) : !d.rows.length ? (
        <p className={`m-0 text-[12px] ${MUTED}`}>No AI service seen in this time range.</p>
      ) : (
        <div className={`flex flex-col gap-2 transition-opacity ${q.isPlaceholderData ? 'opacity-60' : ''}`} aria-busy={q.isFetching}>
          <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0" aria-label="AI services">
            {d.services.map((s) => (
              <li key={s.key} className="rounded-full border border-[#D5DBE3] bg-white px-2.5 py-[2px] text-[11.5px] font-semibold text-[#334155]"
                title={`${s.programs} program(s), ${s.users} user(s)${showHost ? `, ${s.hosts} host(s)` : ''}; last seen ${shortWhen(s.last_seen)}`}>
                {s.name} <span className="tabular-nums opacity-80">{mins(s.minutes)}</span>
              </li>
            ))}
          </ul>
          <table className="w-full table-fixed border-collapse text-[12px] [&_td]:!py-[5px] [&_th]:!py-[5px]" data-ai-net-usage>
            <colgroup>
              <col />{showHost && <col style={{ width: 110 }} />}<col style={{ width: 110 }} /><col style={{ width: 90 }} />
              <col style={{ width: 62 }} /><col style={{ width: 112 }} /><col style={{ width: 96 }} />
            </colgroup>
            <thead>
              <tr className="border-b border-[#E2E5EC]">
                <th scope="col" className={`${TH} text-left`}>AI service</th>
                {showHost && <th scope="col" className={`${TH} text-left`}>Host</th>}
                <th scope="col" className={`${TH} text-left`} title="The program that opened the connections">Program</th>
                <th scope="col" className={`${TH} text-left`} title="The account the program ran as">User</th>
                <th scope="col" className={`${TH} text-right`} title={`Minutes in which a connection was open (sampled every ${d.sample_seconds} s by the agent)`}>Active</th>
                <th scope="col" className={`${TH} text-left`} title="Last time it was seen, in your local time">Last seen</th>
                <th scope="col" className={`${TH} text-left`}>Source</th>
              </tr>
            </thead>
            <tbody>
              {d.rows.map((r) => (
                <tr key={`${r.host_id}|${r.service}|${r.user}|${r.process}`} className="border-b border-[#F1F3F7] align-top last:border-b-0" data-ai-net-row={r.service}>
                  <td className="truncate px-1.5 font-semibold text-[#0F172A]" title={r.service_name}>
                    {r.service_name}
                    <span className={`ml-1 rounded px-1 text-[9.5px] font-bold ${r.match === 'dns' ? 'bg-[#E6F4EA] text-[#1F7A4D]' : 'bg-[#FFF4E0] text-[#9A6410]'}`}
                      title={MATCH_HELP[r.match]}>{r.match === 'dns' ? 'DNS' : 'IP'}</span>
                  </td>
                  {showHost && <td className="truncate px-1.5 text-[#334155]" title={r.host_name ?? undefined}>{r.host_name ?? `#${r.host_id}`}</td>}
                  <td className="truncate px-1.5 text-[#334155]" title={r.process_path ?? r.process ?? undefined}>{r.process ?? <span className={MUTED}>unknown</span>}</td>
                  <td className="truncate px-1.5 text-[#334155]">{r.user ?? <span className={MUTED}>—</span>}</td>
                  <td className={NUM} title={`${r.connections.toLocaleString()} connection(s) open at those minutes, added up; first seen ${shortWhen(r.first_seen)}`}>{mins(r.minutes)}</td>
                  <td className="truncate px-1.5 text-[#475569]">{shortWhen(r.last_seen)}</td>
                  <td className="truncate px-1.5 text-[11px] text-[#64748B]" title={ORIGIN[r.origin]?.tip}>{ORIGIN[r.origin]?.label ?? r.origin}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {d.total_rows > d.rows.length && <p className={`m-0 text-[11.5px] ${MUTED}`}>Showing the {d.rows.length} most recent of {d.total_rows.toLocaleString()}. Choose a shorter range to see the rest.</p>}
          <p className={`m-0 text-[11px] ${MUTED}`}>From the host&apos;s own network connections: no content is read. A web proxy, VPN or encrypted DNS in the browser can hide some services.</p>
        </div>
      )}
    </section>
  );
}
