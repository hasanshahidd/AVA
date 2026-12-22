'use client';

/**
 * AI governance lens for the Performance dashboard: half a row (6 of 12 columns), beside Software licenses.
 *
 * Source: GET /ai-inventory/overview, the same call and cache key as the AI Overview page, so every number
 * matches that screen. Parts the viewer may not see (evaluations, gateway: assets:ai_governance:view) are
 * left out of the payload and the card shows only what came back. Without AI register access the card is
 * not drawn at all (like the Help Desk row), so it never leaves an empty slot.
 */
import type { ReactNode } from 'react';
import Link from 'next/link';
import { BrainCircuit } from 'lucide-react';
import { type AiOverview, registerHref } from '../../assets/_ai/aiApi';
import { BAND, Card, Empty, Eyebrow, Figure, Loading, SEV, Unavailable, nfmt, plural } from './kit';
import { PartLegend, StackBar, type Part } from './charts';
import { LensBoundary } from './LensBoundary';
import { NotFiltered } from './ix';
import { busyOf, type Qs } from './lenses';

const HREF = '/ai/overview';
// Half a row: it shares the row with Software licenses, its four parts as 2 × 2 (left line on the right-hand parts only).
const SPAN = 'md:col-span-2 xl:col-span-6';
const DIVIDER = 'sm:border-l sm:border-[#F1F3F7] sm:pl-6';

export function AiGovernanceLens({ q }: { q: Qs<AiOverview> & { error?: unknown } }) {
  const code = (q.error as { response?: { status?: number } } | undefined)?.response?.status;
  if (code === 401 || code === 403) return null;
  return (
    <LensBoundary title="AI governance" href={HREF} className={SPAN}>
      <AiGovernance q={q} />
    </LensBoundary>
  );
}

function AiGovernance({ q }: { q: Qs<AiOverview> }) {
  const d = q.data;
  let body: ReactNode;
  if (q.isLoading) body = <Loading rows={4} />;
  else if (!d) body = <Unavailable what="AI governance" href={HREF} />;
  else if (!d.kpis.items && !d.gateway?.totals.requests) body = (
    <Empty icon={<BrainCircuit size={16} />} title="No AI found yet"
      body="Install the CAIVA agent or run an agentless scan: CAIVA lists every AI app, model and AI server it finds on PCs and servers, and who approved them."
      href={HREF} cta="Open AI Overview" />
  );
  else body = <Parts d={d} />;
  return (
    <Card title="AI governance" sub="AI found on PCs and servers, its approval, and the AI gateway" href={HREF} cta="Open AI Overview"
      busy={busyOf(q)} className={SPAN} aside={<NotFiltered />}>
      {body}
    </Card>
  );
}

function Parts({ d }: { d: AiOverview }) {
  const k = d.kpis;
  const appr = (key: string) => d.by_approval.find((a) => a.key === key)?.count ?? 0;
  const parts: Part[] = [
    { key: 'approved', label: 'Approved', n: appr('approved'), c: BAND.contained.c },
    { key: 'cond', label: 'Approved with conditions', n: appr('approved_with_conditions'), c: SEV.medium.c },
    { key: 'unreviewed', label: 'Waiting for a decision', n: appr('unreviewed'), c: SEV.low.c },
    { key: 'rejected', label: 'Rejected', n: appr('rejected'), c: SEV.critical.c },
  ];
  const decided = parts.reduce((s, p) => s + p.n, 0);
  const gw = d.gateway;
  const ev = d.evaluations;
  return (
    <div className="flex flex-1 flex-col">
      <div className="grid grid-cols-1 gap-x-6 gap-y-5 sm:grid-cols-2">
        <div className="min-w-0">
          <Eyebrow>AI found</Eyebrow>
          <p className="m-0 mt-1 flex flex-wrap items-baseline gap-x-2">
            <Link href={registerHref()} className="text-[30px] font-semibold leading-none tabular-nums text-[#0F172A] hover:underline">{nfmt(k.items)}</Link>
            <span className="text-[11.5px] text-[#64748B]">AI apps, models and servers on {plural(k.hosts, 'PC or server', 'PCs and servers')}</span>
          </p>
          <div className="mt-3"><StackBar parts={parts} label="AI tools by approval" height={12} /></div>
          <div className="mt-2.5">{decided ? <PartLegend parts={parts} total={decided} />
            : <p className="m-0 text-[11.5px] text-[#64748B]">No AI tool needs an approval yet.</p>}</div>
        </div>

        <div className={`min-w-0 ${DIVIDER}`}>
          <Eyebrow className="mb-1">Needs attention</Eyebrow>
          <Rows rows={[
            { label: 'AI tools not approved', tip: 'Rejected or not reviewed yet', n: k.unapproved, href: '/ai/shadow?view=tools', c: SEV.medium.ink },
            { label: 'AI servers open on the network', tip: 'Their API listens on the network, so other machines can call them', n: k.exposed, href: registerHref({ exposed: '1' }), c: SEV.critical.ink },
            { label: 'High-risk AI items', n: k.high_risk, href: HREF, c: SEV.high.ink },
            { label: 'Running now', n: k.running, href: registerHref() },
            ...(ev ? [{ label: 'Models that failed their test', n: ev.fail, href: '/ai/evaluations?gate=fail', c: SEV.high.ink }] : []),
          ]} />
        </div>

        {d.governance && (
          <div className="min-w-0">
            <Eyebrow className="mb-2">AI gateway · last 7 days</Eyebrow>
            {gw?.totals.requests ? (
              <div className="grid grid-cols-2 gap-3">
                <Figure label="Requests" value={<Link href="/ai/gateway" className="hover:underline">{nfmt(gw.totals.requests)}</Link>} />
                <Figure label="Blocked by guardrails" value={nfmt(gw.totals.blocked)} />
                <Figure label="Errors" value={`${(gw.totals.error_rate * 100).toFixed(1)}%`} />
                <Figure label="Cost" value={`$${gw.totals.cost_usd.toFixed(2)}`} sub={gw.totals.unpriced_requests ? `${nfmt(gw.totals.unpriced_requests)} not priced` : undefined} />
              </div>
            ) : (
              <p className="m-0 text-[11.5px] leading-[1.5] text-[#64748B]">
                No AI calls through the CAIVA gateway yet, so staff reach AI providers with their own keys. <Link href="/ai/gateway" className="font-semibold text-[#005B96] hover:underline">Set up the gateway</Link>
              </p>
            )}
          </div>
        )}

        {d.governance && (
          <div className={`min-w-0 ${DIVIDER}`}>
            <Eyebrow className="mb-1">Model tests (LLM evaluations)</Eyebrow>
            {ev && ev.models ? (
              <Rows rows={[
                { label: 'Passed', n: ev.pass, href: '/ai/evaluations', c: BAND.contained.ink },
                { label: 'Failed', n: ev.fail, href: '/ai/evaluations?gate=fail', c: SEV.critical.ink },
                { label: 'Not finished', n: ev.incomplete, href: '/ai/evaluations' },
                { label: 'Running now', n: ev.active, href: '/ai/evaluations' },
              ]} />
            ) : (
              <p className="m-0 text-[11.5px] leading-[1.5] text-[#64748B]">
                No model tested yet. <Link href="/ai/evaluations" className="font-semibold text-[#005B96] hover:underline">Test a model</Link>
              </p>
            )}
          </div>
        )}
      </div>
      <p className="m-0 mt-auto pt-3 text-[10.5px] text-[#94A3B8]">
        Read from the agent, agentless scans, connectors and the AI gateway. Approve or reject AI tools in Shadow AI.
      </p>
    </div>
  );
}

function Rows({ rows }: { rows: { label: string; tip?: string; n: number; href: string; c?: string }[] }) {
  return (
    <ul className="m-0 flex list-none flex-col p-0">
      {rows.map((r) => (
        <li key={r.label} className="border-b border-[#F1F3F7] text-[12px] last:border-0" title={r.tip ?? r.label}>
          <Link href={r.href} className="flex items-baseline gap-1.5 rounded-[4px] py-[6px] hover:bg-[#F6F7FB] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
            <span className="min-w-0 flex-1 truncate text-[#334155]">{r.label}</span>
            {/* the colour only while the count is non-zero */}
            <b className="min-w-[28px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]" style={r.c && r.n ? { color: r.c } : undefined}>{nfmt(r.n)}</b>
          </Link>
        </li>
      ))}
    </ul>
  );
}
