'use client';

/** PCs (GET /ai-observability/pcs): every PC with AI evidence, and per PC (side panel, ?pc=<asset id>) the keys found
 *  on it, which program talked to which AI service, its calls through the AI gateway (what was masked or blocked, by
 *  rule name) and the AI apps read on it with their chats. No key and no captured text: chats open the session page,
 *  gateway calls the gateway's request log, which keep their own permission for the text. */
import { useEffect, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Search } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { DecisionChip, OutcomeChip, dateOnly, errText } from '@/components/ai/ui';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE, Empty, Failed, Loading, SourceMark, TD, TH, btn, when } from './_ui';

const B = '/ai-observability/pcs';
const PAGE = 50;
type PcRow = {
  host_id: number; host_name: string; ip: string | null; apps: { count: number; names: string[] };
  keys: { count: number; providers: string[] }; ai_services: string[];
  gateway: { calls: number; blocked: number; refused: number }; chats: number; last_seen: string | null;
};
type KeyRow = {
  provider: string; provider_label: string; hint: string | null; fp: string; bank: boolean; account: { id: number; name: string } | null;
  kind: 'env' | 'file'; where: string; scope: string | null; user: string | null; app: string | null; origin: 'agent' | 'agentless';
  first_seen: string | null; last_seen: string | null; gone_at: string | null;
};
type Traffic = { service: string; service_name: string; user: string | null; process: string | null; process_path: string | null;
  first_seen: string | null; last_seen: string | null; minutes: number; connections: number; origin: string };
type GwCall = { id: number; created_at: string | null; key_name: string | null; user: string | null; model: string | null; status_code: number;
  outcome: 'ok' | 'error' | 'blocked'; guardrail_decision: string | null; guardrails: { guardrail: string; action: string; count: number | null }[] };
type App = { source_id: number; name: string; catalogue_key: string | null; origin: string | null; models: string[]; last_seen: string | null;
  chats: number; users: string[]; last_chat: { id: number; at: string | null; title: string | null } | null };
type PcDetail = {
  host: { id: number; name: string; ip: string | null; in_inventory: boolean }; days: number; keys: KeyRow[];
  traffic: { rows: Traffic[]; total_rows: number; has_data: boolean };
  gateway: { calls: number; blocked: number; redacted: number; recent: GwCall[]; refused: { total: number; attempts: number } };
  apps: App[]; rule_hits: { total: number; by_rule: Record<string, number> };
};

const MUTED = { color: T.muted };
const plural = (n: number, w: string) => `${n.toLocaleString()} ${w}${n === 1 ? '' : 's'}`;
const ORIGIN: Record<string, string> = { agent: 'Agent', agentless: 'Agentless' };
const RULE: Record<string, string> = { data_leak: 'data sent', risky_tool: 'risky tool', model_allowlist: 'model not allowed',
  ai_service: 'AI service not approved', budget: 'over budget', unscanned: 'not scanned' };
const head = (cols: string[], right: string[] = []) => (
  <thead><tr>{cols.map((c) => <th key={c} className={`${TH} ${right.includes(c) ? 'text-right' : ''}`}>{c}</th>)}</tr></thead>
);
const row = 'border-b border-[#EEF1F4] last:border-0';
const link = `font-semibold hover:underline ${focusRing}`;
/** A section's empty state: what would fill it. */
const None = ({ children }: { children: ReactNode }) => <p className="px-4 py-3 text-[12.5px]" style={MUTED}>{children}</p>;

function KeysSection({ rows }: { rows: KeyRow[] }) {
  const now = rows.filter((k) => !k.gone_at).length;
  return (
    <Box title={`Keys on this PC (${now})`} sub="AI provider keys in environment variables and files on this PC. Only the last 4 characters are kept."
      right={<Link href="/ai/observability?tab=keys" className={`text-[12px] ${link}`} style={{ color: T.base }}>All keys on PCs</Link>} data-pc-keys="">
      {!rows.length ? <None>No keys found on this PC. Fills when the agent or the agentless scan finds an AI provider key here.</None> : (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col style={{ width: '17%' }} /><col style={{ width: 70 }} /><col style={{ width: '20%' }} /><col /><col style={{ width: '12%' }} /><col style={{ width: 100 }} /></colgroup>
          {head(['Provider', 'Key', 'In CAIVA', 'Where', 'User', 'Last seen'])}
          <tbody>
            {rows.map((k) => (
              <tr key={`${k.fp}-${k.kind}-${k.where}`} className={row} style={k.gone_at ? { opacity: 0.55 } : undefined} data-pc-key={k.bank ? 'bank' : 'other'}>
                <td className={`${TD} truncate`}><Link href="/ai/observability?tab=keys" className={link} style={{ color: T.base }} title="Open Keys on PCs">{k.provider_label}</Link></td>
                <td className={`${TD} font-mono`}>••••{k.hint ?? '????'}</td>
                <td className={`${TD} truncate`}>{k.account ? k.account.name : <span style={{ color: '#92400E' }}>Not registered in CAIVA</span>}</td>
                <td className={TD} title={k.where}>
                  <span className="block truncate font-mono text-[11.5px]">{k.where}</span>
                  <span className="text-[10.5px]" style={MUTED}>{k.kind === 'env' ? 'environment variable' : 'file'}{k.app ? ` · ${k.app}` : ''} · {ORIGIN[k.origin] ?? k.origin}</span>
                </td>
                <td className={`${TD} truncate`}>{k.user ?? <span style={MUTED}>{k.scope === 'machine' ? 'all users' : '—'}</span>}</td>
                <td className={`${TD} tabular-nums`}>{k.gone_at ? <span title="No longer found on the PC">gone {dateOnly(k.gone_at)}</span> : when(k.last_seen)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Box>
  );
}

function TrafficSection({ d }: { d: PcDetail['traffic'] }) {
  return (
    <Box title={`AI traffic (${d.total_rows})`} sub="Which program talked to which AI service, from the PC's own network connections. No content is read." data-pc-traffic="">
      {!d.rows.length ? <None>{d.has_data ? 'No AI service reached from this PC in this period.' : 'No AI traffic seen on this PC. Fills from the CAIVA agent\'s network watch (every minute) or an agentless scan.'}</None> : (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col /><col style={{ width: '24%' }} /><col style={{ width: '14%' }} /><col style={{ width: 70 }} /><col style={{ width: 70 }} /><col style={{ width: 100 }} /></colgroup>
          {head(['Program', 'AI service', 'User', 'Minutes', 'Conns', 'Last seen'], ['Minutes', 'Conns'])}
          <tbody>
            {d.rows.map((r) => (
              <tr key={`${r.process}-${r.service}-${r.user}`} className={row}>
                <td className={`${TD} truncate font-mono text-[11.5px]`} title={r.process_path ?? undefined}>{r.process ?? <span style={MUTED}>unknown program</span>}</td>
                <td className={`${TD} truncate`}>{r.service_name}</td>
                <td className={`${TD} truncate`}>{r.user ?? <span style={MUTED}>—</span>}</td>
                <td className={`${TD} text-right tabular-nums`}>{r.minutes.toLocaleString()}</td>
                <td className={`${TD} text-right tabular-nums`}>{r.connections.toLocaleString()}</td>
                <td className={`${TD} tabular-nums`}>{when(r.last_seen)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Box>
  );
}

function GatewaySection({ g }: { g: PcDetail['gateway'] }) {
  const sub = `${plural(g.calls, 'call')} · ${g.blocked.toLocaleString()} blocked · ${g.redacted.toLocaleString()} masked`
    + (g.refused.attempts ? ` · ${plural(g.refused.attempts, 'refused attempt')}` : '') + '. Prompts and replies open in the request log, for administrators.';
  return (
    <Box title={`AI gateway calls (${g.calls})`} sub={sub} data-pc-gateway="">
      {!g.recent.length ? <None>No calls from this PC through the AI gateway. Fills when an app on this PC calls AI with a CAIVA gateway key.</None> : (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col style={{ width: 100 }} /><col style={{ width: '17%' }} /><col style={{ width: '13%' }} /><col style={{ width: '17%' }} /><col style={{ width: 86 }} /><col /></colgroup>
          {head(['When', 'Key', 'User', 'Model', 'Decision', 'Masked / blocked by'])}
          <tbody>
            {g.recent.map((c) => (
              <tr key={c.id} className={row}>
                <td className={`${TD} tabular-nums`}><Link href={`/ai/gateway?tab=requests&req=${c.id}`} className={link} style={{ color: T.base }}>{when(c.created_at)}</Link></td>
                <td className={`${TD} truncate`}>{c.key_name ?? '—'}</td>
                <td className={`${TD} truncate`}>{c.user ?? <span style={MUTED}>—</span>}</td>
                <td className={`${TD} truncate`}>{c.model ?? '—'}</td>
                <td className={TD}>{c.guardrail_decision ? <DecisionChip decision={c.guardrail_decision} /> : <OutcomeChip outcome={c.outcome} code={c.status_code} />}</td>
                <td className={`${TD} truncate`}>{c.guardrails.length ? c.guardrails.map((x) => `${x.guardrail} (${x.action})`).join(', ') : <span style={MUTED}>—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Box>
  );
}

function AppsSection({ d }: { d: PcDetail }) {
  const hits = Object.entries(d.rule_hits.by_rule).map(([r, n]) => `${n} ${RULE[r] ?? r}`).join(', ');
  const chats = d.apps.reduce((n, a) => n + a.chats, 0);
  return (
    <Box title={`AI apps and chats (${d.apps.length} apps, ${chats} chats)`}
      sub={d.rule_hits.total ? `${plural(d.rule_hits.total, 'rule hit')} (masked findings): ${hits}.` : 'No rule hits in this period.'}
      right={<Link href={`/ai/observability?tab=sessions&host=${d.host.id}`} className={`text-[12px] ${link}`} style={{ color: T.base }}>All chats on this PC</Link>} data-pc-apps="">
      {!d.apps.length ? <None>No AI apps read on this PC. Fills when the agent or the agentless scan finds an AI app&apos;s history here.</None> : (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col style={{ width: '24%' }} /><col style={{ width: 80 }} /><col style={{ width: 56 }} /><col style={{ width: '16%' }} /><col /></colgroup>
          {head(['App', 'Seen by', 'Chats', 'Users', 'Last chat'], ['Chats'])}
          <tbody>
            {d.apps.map((a) => (
              <tr key={a.source_id} className={row}>
                <td className={TD}><span className="flex min-w-0 items-center gap-1.5 font-semibold" style={{ color: T.text }}><SourceMark catalogueKey={a.catalogue_key} name={a.name} size={16} /><span className="truncate">{a.name}</span></span></td>
                <td className={TD}>{a.origin ? ORIGIN[a.origin] ?? a.origin : <span style={MUTED}>Telemetry</span>}</td>
                <td className={`${TD} text-right tabular-nums`}>{a.chats}</td>
                <td className={`${TD} truncate`} title={a.users.join(', ')}>{a.users.join(', ') || <span style={MUTED}>—</span>}</td>
                <td className={`${TD} truncate`}>
                  {a.last_chat ? <Link href={`/ai/observability/sessions/${a.last_chat.id}`} className={link} style={{ color: T.base }} title={a.last_chat.title ?? undefined}>
                    {when(a.last_chat.at)}{a.last_chat.title ? ` · ${a.last_chat.title}` : ''}</Link> : <span style={MUTED}>no chat in this period</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Box>
  );
}

function PcPanel({ id, onClose }: { id: number; onClose: () => void }) {
  const q = useQuery({ queryKey: ['ai-obs', 'pcs', id], queryFn: async () => (await apiClient.get<PcDetail>(`${B}/${id}`)).data });
  const d = q.data;
  return (
    <RightSlidePanel isOpen onClose={onClose} width="w-full max-w-[980px]" title={d ? d.host.name : 'PC'}
      subtitle={d ? `${d.host.ip ?? 'no IP known'} · last ${d.days} days · keys as found now` : undefined}>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} /> : !d ? <Loading what="this PC's AI" /> : (
        <div className="flex flex-col gap-3" data-pc-panel={id}>
          {d.host.in_inventory && <Link href={`/assets/${id}`} className={`self-start text-[12px] ${link}`} style={{ color: T.base }}>Open the asset</Link>}
          <KeysSection rows={d.keys} />
          <TrafficSection d={d.traffic} />
          <GatewaySection g={d.gateway} />
          <AppsSection d={d} />
        </div>
      )}
    </RightSlidePanel>
  );
}

export function PcsTab() {
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const [page, setPage] = useState(1);
  const [pc, setPc] = useUrlState<string>('pc', '');
  useEffect(() => { const t = setTimeout(() => { setQ(text.trim()); setPage(1); }, 300); return () => clearTimeout(t); }, [text]);
  const params = { q: q || undefined, limit: PAGE, offset: (page - 1) * PAGE };
  const s = useQuery({ queryKey: ['ai-obs', 'pcs', params], placeholderData: keepPreviousData,
    queryFn: async () => (await apiClient.get<{ total: number; days: number; rows: PcRow[] }>(B, { params })).data });
  const d = s.data;
  const pages = d ? Math.max(1, Math.ceil(d.total / PAGE)) : 1;
  const pcId = /^\d+$/.test(pc) ? Number(pc) : null;
  return (
    <>
      <Box title="PCs" sub={d ? `${d.total.toLocaleString()} PCs with AI: keys found on them, AI traffic and gateway calls in the last ${d.days} days, AI apps read on them` : undefined}
        right={
          <label className="relative">
            <span className="sr-only">Search PCs</span>
            <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
            <input value={text} onChange={(e) => setText(e.target.value)} maxLength={100} placeholder="PC name or IP" data-obs-pc-search
              className={`w-[260px] rounded-md border bg-white py-1 pl-7 pr-2 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }} />
          </label>
        }>
        {s.isLoading ? <Loading what="PCs" /> : s.isError || !d ? <Failed message="Could not load the PCs." onRetry={() => s.refetch()} /> : !d.rows.length ? (
          <Empty title={q ? 'No PC matches' : 'No PC with AI yet'}>
            {q ? 'Try another name or IP.' : 'PCs show here once the agent or an agentless scan finds an AI app, an AI key or AI traffic on them, or they call the AI gateway.'}
          </Empty>
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className={`w-full table-fixed border-collapse ${DENSE}`} data-obs-pcs>
                <colgroup><col style={{ width: '17%' }} /><col style={{ width: 110 }} /><col /><col style={{ width: '13%' }} /><col style={{ width: '17%' }} /><col style={{ width: 110 }} /><col style={{ width: 60 }} /><col style={{ width: 110 }} /></colgroup>
                {head(['PC', 'IP', 'Apps', 'Keys', 'AI services', 'Gateway calls', 'Chats', 'Last seen'], ['Gateway calls', 'Chats'])}
                <tbody>
                  {d.rows.map((r) => (
                    <tr key={r.host_id} onClick={() => setPc(String(r.host_id))} className={`cursor-pointer hover:bg-[#F7FAFC] ${row}`} data-obs-pc={r.host_id}>
                      <td className={TD}>
                        <button type="button" onClick={(e) => { e.stopPropagation(); setPc(String(r.host_id)); }} className={`block max-w-full truncate border-0 bg-transparent p-0 text-left ${link}`} style={{ color: T.base }}>{r.host_name}</button>
                      </td>
                      <td className={`${TD} truncate tabular-nums`}>{r.ip ?? <span style={MUTED}>—</span>}</td>
                      <td className={`${TD} truncate`} title={r.apps.names.join(', ')}>{r.apps.count ? <><b>{r.apps.count}</b> <span style={MUTED}>{r.apps.names.join(', ')}</span></> : <span style={MUTED}>—</span>}</td>
                      <td className={`${TD} truncate`}>{r.keys.count ? <><b>{r.keys.count}</b> <span style={MUTED}>{r.keys.providers.join(', ')}</span></> : <span style={MUTED}>—</span>}</td>
                      <td className={`${TD} truncate`} title={r.ai_services.join(', ')}>{r.ai_services.join(', ') || <span style={MUTED}>—</span>}</td>
                      <td className={`${TD} text-right tabular-nums`}>{r.gateway.calls ? r.gateway.calls.toLocaleString() : <span style={MUTED}>—</span>}
                        {r.gateway.blocked ? <span className="ml-1 font-semibold" style={{ color: '#9A3412' }}>({r.gateway.blocked} blocked)</span> : null}</td>
                      <td className={`${TD} text-right tabular-nums`}>{r.chats || <span style={MUTED}>—</span>}</td>
                      <td className={`${TD} tabular-nums`}>{when(r.last_seen)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {pages > 1 && (
              <div className="flex items-center justify-end gap-2 border-t px-4 py-2 text-[12px]" style={{ borderColor: T.line, color: T.muted }}>
                Page {page} of {pages}
                <button type="button" className={btn} style={{ borderColor: T.border }} disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Previous</button>
                <button type="button" className={btn} style={{ borderColor: T.border }} disabled={page >= pages} onClick={() => setPage((p) => p + 1)}>Next</button>
              </div>
            )}
          </>
        )}
      </Box>
      {pcId != null && <PcPanel id={pcId} onClose={() => setPc(null)} />}
    </>
  );
}
