'use client';

/** Shadow AI page parts: where-seen chips, the trend chart, the tool / group / use tables and chips. */
import type { ReactNode } from 'react';
import Link from 'next/link';
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { AppWindow, Globe, KeyRound, Network, Puzzle, type LucideIcon } from 'lucide-react';
import { TD, TH } from '@/components/ai/ui';
import { focusRing } from '@/lib/interactive/tokens';
import { fmtWhen } from '../../assets/_ai/aiApi';
import {
  activity, BLOCK_LABEL, BLOCK_STATES, type BlockState, CATEGORY_LABEL, pcHref, registerHref, sessionsHref, WHERE, WHERE_HELP, WHERE_LABEL, type Risk, type ShadowDay, type ShadowGate, type ShadowRow,
  type ShadowTool, type Where,
} from './_api';

export const WHERE_ICON: Record<Where, LucideIcon> = {
  desktop_app: AppWindow, browser_site: Globe, browser_ext: Puzzle, api_key: KeyRound, connector: Network,
};
const WHERE_COLOR: Record<Where, string> = {
  desktop_app: '#2F6FB0', browser_site: '#C2410C', browser_ext: '#7C5CBF', api_key: '#0F8A7E', connector: '#64748B',
};
const RISK_TONE: Record<Risk, string> = {
  high: 'bg-[#FBEAEA] text-[#B23A3A]', medium: 'bg-[#FBF2DF] text-[#9A6410]', low: 'bg-[#F1F4F6] text-[#475569]',
};
const CHIP = 'inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold';
export const ACT = `inline-flex cursor-pointer items-center rounded-[7px] border px-2 py-[2px] text-[11.5px] font-semibold ${focusRing}`;
export const RISK_ORDER: Risk[] = ['high', 'medium', 'low'];

export function RiskChip({ risk, why }: { risk: Risk; why?: string[] }) {
  return <span className={`${CHIP} ${RISK_TONE[risk]}`} title={why?.length ? `Why: ${why.join(', ')}` : undefined}>{risk[0].toUpperCase() + risk.slice(1)}</span>;
}

export function StatusChip({ r }: { r: Pick<ShadowTool, 'status' | 'approval'> }) {
  const why = r.approval.reason ? `Rejected: ${r.approval.reason}` : 'Rejected';
  return r.status === 'rule_broken'
    ? <span className={`${CHIP} bg-[#B23A3A] text-white`} title={why}>Rejected, still used</span>
    : r.status === 'rejected'
      ? <span className={`${CHIP} border border-[#F0C4C4] bg-[#FFF5F5] text-[#B23A3A]`} title={`${why}. Not used since.`}>Rejected</span>
      : <span className={`${CHIP} bg-[#EEF2F7] text-[#334155]`}>Not reviewed</span>;
}

const BLOCK_TONE: Record<BlockState, string> = { blocked: 'text-[#1E7A44]', needs_admin: 'text-[#9A6410]', failed: 'text-[#B23A3A]',
  not_supported: 'text-[#64748B]', not_found: 'text-[#64748B]', unblocked: 'text-[#64748B]' };

/** The browser-block result: one PC's (a row) or PCs per state (a tool), e.g. "Blocked in browsers on 3 PCs · Needs admin on 1". */
export function BlockTag({ block, blocks }: { block?: ShadowRow['block']; blocks?: ShadowTool['blocks'] }) {
  if (block) return <span className={`block text-[11px] font-medium ${BLOCK_TONE[block.state]}`} title={block.detail ?? undefined}>{BLOCK_LABEL[block.state]}</span>;
  const parts = BLOCK_STATES.filter((s) => blocks?.[s]).map((s) => [s, blocks?.[s] as number] as const);
  if (!parts.length) return null;
  return (
    <span className="block text-[11px] font-medium">
      {parts.map(([s, n], i) => <span key={s} className={BLOCK_TONE[s]}>{i ? ' · ' : ''}{BLOCK_LABEL[s]} on {n} PC{n === 1 ? '' : 's'}</span>)}
    </span>);
}

export function WhereIcons({ where }: { where: Where[] }) {
  return (
    <span className="inline-flex items-center gap-1">
      {where.map((w) => { const I = WHERE_ICON[w]; return <span key={w} title={WHERE_LABEL[w]} role="img" aria-label={WHERE_LABEL[w]}><I className="h-3.5 w-3.5" style={{ color: WHERE_COLOR[w] }} aria-hidden /></span>; })}
    </span>
  );
}

/** How the tool can be stopped today. */
export function GateChips({ g }: { g: ShadowGate | null }) {
  if (!g) return null;
  const out: ReactNode[] = [];
  if (g.pc_blocked) out.push(<span key="pc" className={`${CHIP} bg-[#E7F4EC] text-[#1E7A44]`}>Blocked on {g.pc_blocked} PC{g.pc_blocked === 1 ? '' : 's'}</span>);
  if (g.gateway) out.push(<span key="gw" className={`${CHIP} bg-[#E6F0F8] text-[#005B96]`} title="The bank has this provider behind the CAIVA AI gateway: people can use it there instead">Gateway available</span>);
  if (g.network_only) out.push(<span key="net" className={`${CHIP} bg-[#F1F4F6] text-[#475569]`} title="Only the bank's network saw it: block it at the bank's proxy or firewall (rejected tools are in Download block list)">Network only</span>);
  return out.length ? <span className="flex flex-wrap gap-1">{out}</span> : <span className="text-[11px] text-[#94A3B8]">No block</span>;
}

/** All + one chip per where-seen, each with its count; the active one filters everything below. */
export function WhereFilter({ value, counts, onChange }: { value: Where | 'all'; counts: Record<Where, number>; onChange: (v: Where | 'all') => void }) {
  const total = WHERE.reduce((n, w) => n + (counts[w] ?? 0), 0);
  const item = (v: Where | 'all', label: string, n: number, I?: LucideIcon, tip?: string) => (
    <button key={v} type="button" role="radio" aria-checked={value === v} title={tip} onClick={() => onChange(v)}
      className={`inline-flex items-center gap-1.5 rounded-[9px] border px-2.5 py-1 text-[12px] font-semibold ${focusRing} ${value === v ? 'border-[#005B96] bg-[#E6F0F8] text-[#005B96]' : 'border-[#D5DBE3] bg-white text-[#334155] hover:bg-[#F6F7FB]'}`}>
      {I && <I className="h-3.5 w-3.5" aria-hidden style={{ color: v === 'all' ? undefined : WHERE_COLOR[v] }} />}{label}
      <span className="tabular-nums text-[#64748B]">{n.toLocaleString()}</span>
    </button>
  );
  return (
    <div role="radiogroup" aria-label="Where it was seen" className="flex flex-wrap gap-1.5" data-shadow-where>
      {item('all', 'Everywhere', total)}
      {WHERE.map((w) => item(w, WHERE_LABEL[w], counts[w] ?? 0, WHERE_ICON[w], WHERE_HELP[w]))}
    </div>
  );
}

export function TrendBars({ days, only }: { days: ShadowDay[]; only: Where | 'all' }) {
  const keys = only === 'all' ? WHERE : [only];
  const data = days.map((d) => ({ ...d, label: d.day.slice(5) }));
  return (
    <ResponsiveContainer width="100%" height={150}>
      <BarChart data={data} margin={{ top: 4, right: 6, bottom: 0, left: -18 }}>
        <CartesianGrid vertical={false} stroke="#EEF1F5" />
        <XAxis dataKey="label" tick={{ fontSize: 10.5, fill: '#64748B' }} interval="preserveStartEnd" />
        <YAxis allowDecimals={false} tick={{ fontSize: 10.5, fill: '#64748B' }} />
        <Tooltip contentStyle={{ fontSize: 12, borderRadius: 8 }} />
        {keys.map((w) => <Bar key={w} dataKey={w} name={WHERE_LABEL[w]} stackId="a" fill={WHERE_COLOR[w]} isAnimationActive={false} />)}
      </BarChart>
    </ResponsiveContainer>
  );
}

/** A date without the time (the time is in the hover). */
const day = (s: string | null) => s ? <span title={fmtWhen(s)}>{new Date(/([zZ]|[+-]\d\d:\d\d)$/.test(s) ? s : `${s}Z`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}</span> : '—';

const Tool = ({ name, category, isNew }: { name: string; category: string; isNew?: boolean }) => (
  <span className="flex min-w-0 flex-col">
    <span className="flex items-center gap-1.5 truncate font-semibold text-[#0F172A]">{name}
      {isNew && <span className={`${CHIP} bg-[#E6F0F8] text-[#005B96]`}>New this week</span>}</span>
    <span className="text-[11px] text-[#64748B]">{CATEGORY_LABEL[category] ?? category}</span>
  </span>
);

const LINK = `font-semibold text-[#005B96] hover:underline ${focusRing}`;

/** The row's way out: the tool in the AI register, and its AI Observability sessions when there are some. */
const ToolLinks = ({ name, toolKey, sessions, hostId }: { name: string; toolKey: string; sessions: boolean; hostId?: number | null }) => (
  <span className="mt-0.5 flex gap-2 text-[11px]">
    <Link href={registerHref(name)} className={LINK} title="This tool in the AI register">AI register</Link>
    {sessions && <Link href={sessionsHref(toolKey, hostId)} className={LINK} title="Its sessions in AI Observability">Sessions</Link>}
  </span>
);

export function ToolsTable({ tools, canEdit, onDecide, onOpen }: {
  tools: ShadowTool[]; canEdit: boolean; onDecide: (t: ShadowTool, s: 'approved' | 'rejected') => void; onOpen: (key: string) => void;
}) {
  return (
    <table className="w-full border-collapse" style={{ minWidth: 720 }} data-shadow-tools>
      <thead><tr>{['AI tool', 'Status · risk', 'Seen in', 'People · PCs', 'Can it be stopped', ''].map((h, i) =>
        <th key={i} className={TH}>{h}</th>)}</tr></thead>
      <tbody>{tools.map((t) => (
        <tr key={t.key} className="border-t border-[#EEF1F5] hover:bg-[#FAFCFE]" data-shadow-tool={t.key}>
          <td className={TD}><button type="button" onClick={() => onOpen(t.key)} className={`cursor-pointer border-0 bg-transparent p-0 text-left ${focusRing}`} title="Show every use of this tool">
            <Tool name={t.name} category={t.category} isNew={t.new} /></button>
            <ToolLinks name={t.catalogue_name ?? t.name} toolKey={t.key} sessions={t.sessions} /></td>
          <td className={TD}><span className="flex flex-col items-start gap-1"><StatusChip r={t} /><BlockTag blocks={t.blocks} /><RiskChip risk={t.risk} /></span></td>
          <td className={TD}><WhereIcons where={t.where} /></td>
          <td className={`${TD} whitespace-nowrap tabular-nums`} title={`${t.people} people on ${t.pcs} PCs`}>{t.people || '—'} · {t.pcs || '—'}
            <span className="block text-[11px] text-[#64748B]">last {day(t.last_seen)}</span></td>
          <td className={TD}><GateChips g={t.gate} /></td>
          <td className={`${TD} whitespace-nowrap text-right`}>{canEdit && <span className="inline-flex gap-1">
            <button type="button" onClick={() => onDecide(t, 'approved')} className={`${ACT} border-[#B7DCC5] bg-white text-[#1E7A44] hover:bg-[#F0F9F3]`}>Approve</button>
            {t.status === 'unreviewed' && <button type="button" onClick={() => onDecide(t, 'rejected')} className={`${ACT} border-[#F0C4C4] bg-white text-[#B23A3A] hover:bg-[#FFF5F5]`}>Reject</button>}
          </span>}</td>
        </tr>))}</tbody>
    </table>
  );
}

export type Group = { id: string; label: string; sub?: string | null; tools: string[]; uses: number; where: Where[]; last_seen: string | null; risk: Risk };

export function GroupTable({ head, groups, onOpen }: { head: string; groups: Group[]; onOpen: (id: string) => void }) {
  return (
    <table className="w-full border-collapse" style={{ minWidth: 760 }} data-shadow-groups>
      <thead><tr>{[head, 'Unapproved AI tools', 'Uses', 'Where seen', 'Risk', 'Last seen'].map((h) => <th key={h} className={TH}>{h}</th>)}</tr></thead>
      <tbody>{groups.map((g) => (
        <tr key={g.id} className="border-t border-[#EEF1F5] hover:bg-[#FAFCFE]">
          <td className={TD}><button type="button" onClick={() => onOpen(g.id)} className={`cursor-pointer border-0 bg-transparent p-0 text-left font-semibold text-[#005B96] hover:underline ${focusRing}`}>{g.label}</button>
            {g.sub && <span className="block text-[11px] text-[#64748B]">{g.sub}</span>}</td>
          <td className={TD}>{g.tools.slice(0, 4).join(', ')}{g.tools.length > 4 ? ` and ${g.tools.length - 4} more` : ''}</td>
          <td className={`${TD} tabular-nums`}>{g.uses}</td>
          <td className={TD}><WhereIcons where={g.where} /></td>
          <td className={TD}><RiskChip risk={g.risk} /></td>
          <td className={`${TD} whitespace-nowrap`}>{day(g.last_seen)}</td>
        </tr>))}</tbody>
    </table>
  );
}

const personLabel = (u: string | null) => !u ? '—' : u.startsWith('p:') ? 'a person (name hidden)' : u;

export function UsesTable({ rows, tools, canEdit, onDecide, onBlock }: {
  rows: ShadowRow[]; tools: ShadowTool[]; canEdit: boolean; onDecide: (r: ShadowRow, s: 'approved' | 'rejected') => void;
  /** a website or extension row: block one of its sites / extension ids in the browsers of that row's PC */
  onBlock?: (r: ShadowRow, target: string) => void;
}) {
  const byKey = new Map(tools.map((t) => [t.key, t]));
  return (
    <table className="w-full border-collapse" style={{ minWidth: 980 }} data-shadow-uses>
      <thead><tr>{['AI tool', 'Person', 'PC', 'Where seen', 'First seen', 'Last seen', 'Activity', 'Status', 'Risk', ''].map((h, i) => <th key={i} className={TH}>{h}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => {
        const I = WHERE_ICON[r.where];
        return (
          <tr key={`${r.key}|${r.where}|${r.host_id}|${r.user}|${i}`} className={`border-t border-[#EEF1F5] ${r.status === 'rule_broken' ? 'bg-[#FFF7F7]' : 'hover:bg-[#FAFCFE]'}`}>
            <td className={TD}><Tool name={r.name} category={r.category} />
              <ToolLinks name={byKey.get(r.key)?.catalogue_name ?? r.name} toolKey={r.key} sessions={!!byKey.get(r.key)?.sessions} hostId={r.host_id} /></td>
            <td className={TD}>{personLabel(r.user)}{r.account === 'company' && <span className="block text-[11px] text-[#1E7A44]">company account</span>}</td>
            <td className={TD}>{r.host_id ? <Link href={pcHref(r.host_id)} className={LINK} title="This PC's AI tab">{r.host_name ?? `PC ${r.host_id}`}</Link> : '—'}{r.department && <span className="block text-[11px] text-[#64748B]">{r.department}</span>}</td>
            <td className={TD}><span className="inline-flex items-center gap-1 font-medium" title={WHERE_HELP[r.where]}><I className="h-3.5 w-3.5" style={{ color: WHERE_COLOR[r.where] }} aria-hidden />{WHERE_LABEL[r.where]}</span>
              <span className="block max-w-[220px] truncate text-[11px] text-[#64748B]" title={r.via.join(', ')}>{r.via.join(', ')}</span></td>
            <td className={`${TD} whitespace-nowrap`}>{day(r.first_seen)}</td>
            <td className={`${TD} whitespace-nowrap`}>{day(r.last_seen)}</td>
            <td className={`${TD} whitespace-nowrap tabular-nums`}>{activity(r)}</td>
            <td className={TD}><StatusChip r={r} /><BlockTag block={r.block} /></td>
            <td className={TD}><RiskChip risk={r.risk} why={r.risk_reasons} /></td>
            <td className={`${TD} whitespace-nowrap text-right`}>{canEdit && <span className="inline-flex gap-1">
              <button type="button" onClick={() => onDecide(r, 'approved')} className={`${ACT} border-[#B7DCC5] bg-white text-[#1E7A44] hover:bg-[#F0F9F3]`}>Approve</button>
              {r.status === 'unreviewed' && <button type="button" onClick={() => onDecide(r, 'rejected')} className={`${ACT} border-[#F0C4C4] bg-white text-[#B23A3A] hover:bg-[#FFF5F5]`}>Reject</button>}
              {onBlock && r.host_id && r.targets.length > 0 && (
                <select value="" onChange={(e) => e.target.value && onBlock(r, e.target.value)} aria-label={`Block ${r.name} in the browsers of this PC`}
                  className={`${ACT} border-[#D5DCE5] bg-white text-[#334155]`} title="Block it in Chrome, Edge and Firefox on this PC">
                  <option value="">Block in browsers…</option>
                  {r.targets.map((t) => <option key={t} value={t}>{t}</option>)}
                </select>)}
            </span>}</td>
          </tr>);
      })}</tbody>
    </table>
  );
}
