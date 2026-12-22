'use client';

/** "Needs your attention" on the AI Overview: equal tiles (icon, title, one line, action); a tile opens a side drawer
 *  with the details behind it (the open findings, the tools not approved, the PCs going around the gateway, how to
 *  set the gateway up), each row linking to where it is handled. Data: the overview and summary the page already
 *  reads, the AI gateway's bypass view, and GET /ai-observability/evidence for the findings. */
import type { ReactNode } from 'react';
import { useMemo } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { AlertOctagon, AlertTriangle, ArrowRight, CheckCircle2, Info, type LucideIcon } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { focusRing } from '@/lib/interactive/tokens';
import { fmtWhen, type AiOverview, type AiOverviewItem } from '../../assets/_ai/aiApi';
import { RULE_LABEL, type RuleHit, type RuleKey } from '../observability/_api';
import type { Bypass } from '../gateway/_api';
import { LINK, MUTED, PanelEmpty } from './_parts';
import { EVIDENCE_RANGE, getEvidence } from './_summary';

export type Tone = 'critical' | 'serious' | 'warning' | 'info';
/** label: the drawer's title in plain words; text: the tile's title line; detail: its one sub-line; where: the page href opens */
export type AttentionItem = { key: string; tone: Tone; label: string; text: ReactNode; detail: ReactNode; href: string; action: string; where: string };
const TONE: Record<Tone, { icon: LucideIcon; ink: string; bg: string; label: string }> = {
  critical: { icon: AlertOctagon, ink: '#B23A3A', bg: '#FBEAEA', label: 'Critical' },
  serious: { icon: AlertTriangle, ink: '#A4511F', bg: '#FCEEE4', label: 'Serious' },
  warning: { icon: AlertTriangle, ink: '#9A6410', bg: '#FDF4E3', label: 'Warning' },
  info: { icon: Info, ink: '#2E63A8', bg: '#E9F1FB', label: 'To set up' },
};
const ORDER: Tone[] = ['critical', 'serious', 'warning', 'info'];
/** Vulnerabilities register statuses that close a finding (vuln_management/dedup_count.py) */
const CLOSED = new Set(['resolved', 'remediated', 'verified', 'closed', 'accepted', 'false_positive', 'auto_closed_decommissioned', 'auto_closed_fixed']);

/** Every tile the same height and layout: icon, a one-line title, a one-line detail, the action. */
export function Attention({ items, onOpen }: { items: AttentionItem[]; onOpen: (key: string) => void }) {
  const sorted = [...items].sort((a, b) => ORDER.indexOf(a.tone) - ORDER.indexOf(b.tone));
  return (
    <section aria-labelledby="ai-attention" className="rounded-[13px] border border-[#E2E5EC] bg-white px-3 py-2" data-ai-attention>
      <h2 id="ai-attention" className="m-0 pb-1 text-[12px] font-bold uppercase tracking-[.05em] text-[#334155]">Needs your attention</h2>
      {!sorted.length ? (
        <p className="m-0 flex items-center gap-1.5 py-1 text-[12.5px] text-[#1F7A54]"><CheckCircle2 className="h-4 w-4" aria-hidden />Nothing needs you now.</p>
      ) : (
        <ul className="m-0 grid list-none gap-1.5 p-0 lg:grid-cols-2" style={{ gridAutoRows: '1fr' }}>
          {sorted.map((i, n) => {
            const t = TONE[i.tone];
            const I = t.icon;
            return (
              // an odd last box spans the row, so no empty gap is left beside it
              <li key={i.key} data-ai-attention-item={i.key} className={n === sorted.length - 1 && sorted.length % 2 ? 'lg:col-span-2' : undefined}>
                <button type="button" onClick={() => onOpen(i.key)} aria-haspopup="dialog" title={`${i.label}. Open the details.`}
                  className={`group flex h-[54px] w-full cursor-pointer items-center gap-2.5 rounded-[9px] border border-transparent px-2.5 text-left hover:border-[#D5DBE3] ${focusRing}`}
                  style={{ background: t.bg }}>
                  <I className="h-4 w-4 shrink-0" style={{ color: t.ink }} aria-hidden />
                  <span className="sr-only">{t.label}:</span>
                  <span className="flex min-w-0 flex-1 flex-col justify-center">
                    <span className="truncate text-[12.5px] leading-[1.35] text-[#0F172A]">{i.text}</span>
                    <span className="truncate text-[11px] leading-[1.35] text-[#475569]">{i.detail}</span>
                  </span>
                  <span className="inline-flex w-[76px] shrink-0 items-center justify-end gap-0.5 text-[11.5px] font-semibold" style={{ color: t.ink }}>
                    {i.action}<ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" aria-hidden />
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

const TH = 'ix-thead px-2 py-1.5 text-left text-[10.5px] uppercase tracking-[.04em]';
const TD = 'px-2 py-1.5 align-top text-[12px] text-[#334155]';
const pc = (id: number | null, name: string | null | undefined) =>
  id ? <Link href={`/assets/${id}`} className={`font-semibold ${LINK}`}>{name || `Asset #${id}`}</Link> : <span className={MUTED}>{name || 'PC not linked'}</span>;

type Finding = { id: number; status: string; hits: RuleHit[]; last: RuleHit };

/** Open findings raised by the AI usage rules, one row per finding (its hits folded in), newest first. */
function Findings({ rule, other }: { rule?: RuleKey; other?: boolean }) {
  const q = useQuery({ queryKey: ['ai-obs', 'evidence', 'overview', rule ?? 'all'], queryFn: () => getEvidence(rule), staleTime: 60_000 });
  const rows = useMemo(() => {
    const m = new Map<number, Finding>();
    (q.data?.rows ?? []).filter((h) => h.finding_id && !CLOSED.has(h.finding_status ?? '') && (!other || h.rule !== 'data_leak')).forEach((h) => {
      const f = m.get(h.finding_id!);
      m.set(h.finding_id!, f ? { ...f, hits: [...f.hits, h], last: h.created_at > f.last.created_at ? h : f.last }
        : { id: h.finding_id!, status: h.finding_status ?? 'open', hits: [h], last: h });
    });
    return Array.from(m.values()).sort((a, b) => b.last.created_at.localeCompare(a.last.created_at));
  }, [q.data, other]);
  if (q.isLoading) return <PanelEmpty>Loading the findings…</PanelEmpty>;
  if (q.isError) return <PanelEmpty>The findings could not be read. <button type="button" onClick={() => q.refetch()} className={`cursor-pointer border-0 bg-transparent p-0 ${LINK}`}>Try again</button></PanelEmpty>;
  if (!rows.length) return <PanelEmpty>No open finding with a hit in the last {EVIDENCE_RANGE.replace('d', ' days')}.</PanelEmpty>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse" data-ai-attention-findings>
        <caption className="sr-only">Open findings, newest hit first</caption>
        <thead><tr><th className={TH} scope="col">PC and app</th><th className={TH} scope="col">What was sent</th><th className={`${TH} text-right`} scope="col">Hits</th><th className={TH} scope="col">Last</th><th className={TH} scope="col"><span className="sr-only">Open</span></th></tr></thead>
        <tbody>
          {rows.map((f) => (
            <tr key={f.id} className="border-b border-[#EEF1F4]" data-ai-finding={f.id}>
              <td className={TD}>{pc(f.last.host_asset_id, f.last.host_name)}<span className="block text-[11px] text-[#64748B]">{f.last.source ?? 'AI app'}</span></td>
              <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                <b className="font-semibold text-[#0F172A]">{other ? `${RULE_LABEL[f.last.rule] ?? f.last.rule}: ` : ''}{f.last.subject}</b>
                <span className="block text-[11px] text-[#64748B]">{f.last.detail}</span>
              </td>
              <td className={`${TD} text-right tabular-nums`}>{f.hits.length.toLocaleString()}</td>
              <td className={`${TD} whitespace-nowrap text-[11px]`}>{fmtWhen(f.last.created_at)}</td>
              <td className={`${TD} whitespace-nowrap text-right text-[11.5px]`}>
                <Link href={`/vulnerabilities/${f.id}`} className={`font-semibold ${LINK}`}>Finding</Link>
                {f.last.session_id && <Link href={`/ai/observability/sessions/${f.last.session_id}`} className={`ml-2 ${LINK}`}>Session</Link>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const STATE: Record<string, { label: string; cls: string }> = {
  rejected: { label: 'Rejected', cls: 'bg-[#FBEAEA] text-[#B23A3A]' }, unreviewed: { label: 'Not reviewed', cls: 'bg-[#FDF4E3] text-[#9A6410]' },
};

/** AI items (not approved, or exposed): the item opens its drawer, Decide goes to AI Observability > AI tools. */
function Items({ items, onOpenItem, exposed }: { items: AiOverviewItem[]; onOpenItem: (id: string) => void; exposed?: boolean }) {
  if (!items.length) return <PanelEmpty>None right now.</PanelEmpty>;
  return (
    <table className="w-full border-collapse" data-ai-attention-items>
      <thead><tr><th className={TH} scope="col">AI tool</th><th className={TH} scope="col">Where</th><th className={TH} scope="col">{exposed ? 'Risk' : 'State'}</th><th className={TH} scope="col"><span className="sr-only">Action</span></th></tr></thead>
      <tbody>
        {[...items].sort((a, b) => (a.approval === 'rejected' ? 0 : 1) - (b.approval === 'rejected' ? 0 : 1) || b.risk - a.risk).map((i) => (
          <tr key={i.id} className="border-b border-[#EEF1F4]" data-ai-attention-row={i.id}>
            <td className={TD}>
              <button type="button" onClick={() => onOpenItem(i.id)} className={`inline-flex cursor-pointer items-center gap-1.5 border-0 bg-transparent p-0 text-left font-semibold ${LINK}`}>
                <BrandLogo kind="ai" id={i.key} name={i.name} category={i.category} size={16} decorative />{i.name}
              </button>
              <span className="block text-[11px] text-[#64748B]">{i.category_label}</span>
            </td>
            <td className={TD}>{i.host_asset_id ? pc(i.host_asset_id, i.host_name) : <span className={MUTED}>{i.platform}</span>}</td>
            <td className={TD}>{exposed ? <span className="tabular-nums">{Math.round(i.risk)}</span>
              : <span className={`inline-flex rounded-full px-1.5 py-px text-[10.5px] font-semibold ${STATE[i.approval]?.cls ?? ''}`}>{STATE[i.approval]?.label ?? i.approval}</span>}</td>
            <td className={`${TD} whitespace-nowrap text-right text-[11.5px]`}>
              {exposed ? <button type="button" onClick={() => onOpenItem(i.id)} className={`cursor-pointer border-0 bg-transparent p-0 font-semibold ${LINK}`}>Open</button>
                : <Link href="/ai/observability?tab=tools" className={`font-semibold ${LINK}`}>{i.approval === 'rejected' ? 'Review' : 'Approve / decide'}</Link>}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function BypassRows({ b }: { b: Bypass | undefined }) {
  if (!b) return <PanelEmpty>Loading…</PanelEmpty>;
  if (!b.rows.length) return <PanelEmpty>No PC called an AI provider directly in the last 7 days.</PanelEmpty>;
  return (
    <table className="w-full border-collapse" data-ai-attention-bypass>
      <thead><tr><th className={TH} scope="col">PC</th><th className={TH} scope="col">Provider and program</th><th className={`${TH} text-right`} scope="col">Calls</th><th className={TH} scope="col">Last seen</th></tr></thead>
      <tbody>
        {b.rows.map((r) => (
          <tr key={`${r.host_id}|${r.service}|${r.process}|${r.user}`} className="border-b border-[#EEF1F4]">
            <td className={TD}>{pc(r.host_id, r.host_name)}{r.user && <span className="block text-[11px] text-[#64748B]">{r.user}</span>}</td>
            <td className={TD}><b className="font-semibold text-[#0F172A]">{r.service_name}</b><span className="block font-mono text-[11px] text-[#64748B]">{r.process ?? 'program unknown'}</span></td>
            <td className={`${TD} text-right tabular-nums`} title="Connections open at the sampled minutes">{r.connections.toLocaleString()}</td>
            <td className={`${TD} whitespace-nowrap text-[11px]`}>{fmtWhen(r.last_seen)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const Say = ({ children }: { children: ReactNode }) => <p className="m-0 text-[12.5px] leading-relaxed text-[#334155]">{children}</p>;

/** The drawer for one tile: what is behind the number, and where to act on it. */
export function AttentionDrawer({ item, d, bypass, onClose, onOpenItem }: {
  item: AttentionItem; d: AiOverview; bypass: Bypass | undefined; onClose: () => void; onOpenItem: (id: string) => void;
}) {
  const body: Record<string, ReactNode> = {
    'data-leak': <><Say>Secrets (keys, tokens, passwords) or personal data (card numbers, IBANs, CNICs) that people pasted into an AI app, read from the chats on their PCs. Each finding is open in the Vulnerabilities register until someone closes it; rotate any secret that left.</Say><Findings rule="data_leak" /></>,
    'rule-findings': <><Say>Findings the other AI usage rules raised: models outside the allow-list, risky tools run on sensitive hosts, AI services not on the approved list.</Say><Findings other /></>,
    unapproved: <><Say>AI tools on your assets that are rejected or not reviewed yet. Decide once for the organization (or per PC) in Shadow AI, which also shows who uses each one and where; a tool name opens its details.</Say><Items items={d.items.filter((i) => i.unapproved)} onOpenItem={onOpenItem} /></>,
    exposed: <><Say>AI servers whose API listens on the network, so other machines can call them (and read their models and prompts if there is no authentication).</Say><Items items={d.items.filter((i) => i.exposed)} onOpenItem={onOpenItem} exposed /></>,
    bypass: <><Say>Programs on these PCs reached an AI provider&apos;s API directly, not through the CAIVA AI gateway, so no guardrail saw what they sent. {bypass?.advice}</Say><BypassRows b={bypass} /></>,
    gateway: <>
      <Say>The CAIVA AI gateway sits between your staff&apos;s apps and the AI providers. Apps get a CAIVA gateway key instead of the provider&apos;s key; every call then passes CAIVA&apos;s guardrails (secrets and personal data hidden, prompt attacks stopped), is logged per PC and person, and is costed.</Say>
      <Say>Until a route is set up, staff use the providers with their own keys: nothing they send is checked or logged{bypass?.rows.length ? `, and ${new Set(bypass.rows.map((r) => r.host_id)).size} PC(s) are already calling providers directly` : ''}.</Say>
      <ol className="m-0 flex list-decimal flex-col gap-1 pl-5 text-[12.5px] text-[#334155]">
        <li>Add the provider connection (Administration &gt; AI model connections).</li><li>Create a route for each model staff may use.</li>
        <li>Give each app a gateway key, then block the providers&apos; APIs for everything but the CAIVA server.</li>
      </ol>
    </>,
    'eval-fail': <><Say>Models whose latest evaluation failed its quality gate.</Say>
      <ul className="m-0 flex list-none flex-col p-0">{(d.evaluations?.recent ?? []).filter((x) => x.gate === 'fail').map((x) => (
        <li key={x.experiment_id} className="border-b border-[#EEF1F4] py-1.5 text-[12px]"><Link href={`/ai/evaluations/${x.experiment_id}`} className={`font-semibold ${LINK}`}>{x.name}</Link>
          <span className="ml-1.5 font-mono text-[11px] text-[#64748B]">{x.model}</span>{x.failed.length ? <span className="block text-[11px] text-[#64748B]">Failed: {x.failed.join(', ')}</span> : null}</li>))}</ul></>,
    masking: <Say>Chat text is kept as people typed it: personal data stays readable to whoever may read captured text. Turn masking on in AI Observability &gt; Rules (secrets are always masked).</Say>,
    usage: <Say>No AI chats have been read yet. Install the CAIVA agent on PCs (or run an agentless scan) so it reads AI apps&apos; chat history, or point an app&apos;s telemetry at CAIVA.</Say>,
  };
  return (
    <RightSlidePanel isOpen onClose={onClose} width="w-full max-w-2xl" title={item.label}
      footer={<Link href={item.href} className={`inline-flex items-center gap-1 text-[12.5px] font-semibold ${LINK}`}>{item.action} in {item.where}<ArrowRight className="h-3.5 w-3.5" aria-hidden /></Link>}>
      <div className="flex flex-col gap-2.5" data-ai-attention-drawer={item.key}>{body[item.key] ?? <Say>{item.text}</Say>}</div>
    </RightSlidePanel>
  );
}
