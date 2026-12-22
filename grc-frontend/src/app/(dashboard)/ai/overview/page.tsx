'use client';

export const dynamic = 'force-dynamic';

/*
 * AI Governance > AI Overview: the page an organization's CISO opens first. Top to bottom it answers: is anything on fire
 * (Needs your attention), how much AI do we have and use (tiles, each against the previous period), how is it used
 * over time and with which models, which apps / people / PCs use it most, is sensitive data going into it (rule hits
 * and their open findings), which hosts carry the riskiest AI, and evaluations / gateway / recent events.
 * Data: GET /ai-inventory/overview (inventory, hosts, events, evaluations, gateway; assets:asset_inventory:view) and,
 * with assets:ai_governance:view, GET /ai-observability/summary (every usage number, one range), /settings (masking)
 * and GET /ai-gateway/bypass (AI used around the gateway). A part whose data is missing says so; never a row of zeros.
 * Counting rule: AI items are counted as AI items only, never added to asset totals.
 */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle, BrainCircuit, Coins, MessagesSquare, RefreshCw, Server, ShieldAlert, Sparkles, Users, X,
} from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { PageHeader } from '@/components/ui/PageHeader';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { Segmented } from '@/components/ai/ui';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { usePermissions } from '@/hooks/usePermissions';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing } from '@/lib/interactive/tokens';
import { AiAssetPanel } from '../../assets/_ai/AiAssetPanel';
import { compact, usd } from '../../assets/_ai/AiActivity';
import {
  aiItem, aiItemKey, aiOverview, aiOverviewKey, catLabel, fmtWhen, isGatewayRow, registerHref, SOURCE_LABEL,
  type AiApprovalStatus, type AiOverview, type AiOverviewItem, type AiSource,
} from '../../assets/_ai/aiApi';
import { getSettings, QK, RULE_LABEL, type Range, type RuleKey } from '../observability/_api';
import { getBypass, type Bypass } from '../gateway/_api';
import { getRegisters, getSummary, registersKey, summaryKey, type Registers, type UsageSummary } from './_summary';
import { Attention, AttentionDrawer, type AttentionItem } from './_attention';
import {
  Bars, Delta, EvaluationsPanel, EventsList, GatewayPanel, HostsTable, Kpi, LINK, Panel, PanelEmpty, Spark, TrendChart, trendSince, ViewAll,
} from './_parts';
import {
  ApprovalBadge, appMark, METRIC_LABEL, ModelsPanel, RulesPanel, seriesOf, TopList, UsageChart, type Metric,
} from './_usage';

const HOSTS_SHOWN = 8;
const USAGE_H = 248;     // usage chart / models: one row lines up
const LOWER_H = 300;     // rule hits / hosts / evaluations / gateway / events
const RANGE_OPTIONS = [{ value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }, { value: '90d', label: '90 days' }] as const;
type OverviewRange = (typeof RANGE_OPTIONS)[number]['value'];
const RANGE_KEYS = RANGE_OPTIONS.map((r) => r.value);
const METRICS: { value: Metric; label: string }[] = (['turns', 'tokens', 'cost_usd'] as Metric[]).map((m) => ({ value: m, label: METRIC_LABEL[m] }));
const BTN = `inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] no-underline hover:bg-[#F6F7FB] ${focusRing}`;
const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
const status = (err: unknown) => (err as { response?: { status?: number } } | null)?.response?.status ?? 0;
const APPROVAL_RANK: AiApprovalStatus[] = ['rejected', 'unreviewed', 'approved_with_conditions', 'approved'];
const INSTALLED_H = 230;
/** What is installed: the discovery trend and the five breakdowns, one tab each */
type InstalledTab = 'trend' | 'category' | Dim;
const INSTALLED_TABS: { value: InstalledTab; label: string }[] = [{ value: 'trend', label: 'Found over time' }, { value: 'category', label: 'Category' },
  { value: 'provider', label: 'Provider' }, { value: 'family', label: 'Model family' }, { value: 'platform', label: 'Where it runs' }, { value: 'source', label: 'Found by' }];
type Dim = 'provider' | 'family' | 'platform' | 'source';
const DIM_LABEL: Record<Dim, string> = { provider: 'Provider', family: 'Model family', platform: 'Where it runs', source: 'Found by' };
const matches = (i: AiOverviewItem, dim: Dim, v: string) =>
  dim === 'provider' ? (i.provider ?? 'Various / unknown') === v : dim === 'family' ? i.families.includes(v)
    : dim === 'platform' ? i.platform === v : i.sources.includes(v as AiSource);

function Skeleton() {
  return (
    <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading the AI overview">
      <div className="h-[86px] animate-pulse rounded-[13px] bg-[#EEF1F5]" />
      <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
        {Array.from({ length: 6 }, (_, i) => <div key={i} className="h-[112px] animate-pulse rounded-[11px] bg-[#EEF1F5]" />)}
      </div>
      <div className="grid grid-cols-1 gap-2 xl:grid-cols-3">
        {Array.from({ length: 3 }, (_, i) => <div key={i} className="h-[260px] animate-pulse rounded-[13px] bg-[#EEF1F5]" />)}
      </div>
    </div>
  );
}

/** The AI item drawer, opened in place: the row comes from GET /ai-inventory/items/{id} (same cache as the panel). */
function ItemDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const q = useQuery({ queryKey: aiItemKey(id), queryFn: () => aiItem(id), staleTime: 60_000 });
  const r = q.data;
  return (
    <RightSlidePanel isOpen onClose={onClose} width="w-full max-w-2xl" title={r?.name ?? 'AI item'}
      subtitle={r ? (isGatewayRow(r) ? `${catLabel(r)} · AI gateway route` : `${catLabel(r)} on ${r.host_name}`) : undefined}>
      {q.isLoading ? <p className="m-0 text-[12px] text-[#64748B]">Loading…</p>
        : q.isError || !r ? (
          <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">This AI item could not be loaded (it may be no longer seen, or you may not have access to the inventory).{' '}
            <button type="button" onClick={() => q.refetch()} className={`cursor-pointer border-0 bg-transparent p-0 font-semibold ${LINK}`}>Try again</button></p>
        ) : (
          <AiAssetPanel r={r} canEdit={hasPermission('assets:asset_inventory:edit')} canTrack={hasPermission('assets:asset_inventory:create')}
            onTracked={() => qc.invalidateQueries({ queryKey: ['ai-inventory'] })} />
        )}
    </RightSlidePanel>
  );
}

const names = (xs: (string | null | undefined)[], most = 3) => {
  const u = Array.from(new Set(xs.filter((x): x is string => !!x)));
  return u.slice(0, most).join(', ') + (u.length > most ? ` and ${u.length - most} more` : '');
};

/** What needs someone now, from every source on the page; a control that matters and is off is one of them.
 *  Every tile: a title line and one detail line (the tiles are the same height); it opens its drawer (_attention). */
function attentionItems(d: AiOverview, s: UsageSummary | undefined, masking: boolean | null, bypass: Bypass | undefined, rangeLabel: string, reg?: Registers): AttentionItem[] {
  const k = d.kpis;
  const out: AttentionItem[] = [];
  const open = s?.open_findings;
  const leaks = open?.by_rule.data_leak ?? 0;
  if (leaks) {
    const hits = s?.rules.filter((r) => r.rule === 'data_leak').reduce((n, r) => n + r.count, 0) ?? 0;
    out.push({ key: 'data-leak', where: 'AI Observability > Rules', tone: 'critical', href: '/ai/observability?tab=rules', action: 'Review', label: 'Secret or personal data sent to an AI app',
      text: <><b>{plural(leaks, 'open finding')}</b>: secret or personal data sent to an AI app</>,
      detail: hits ? `${compact(hits)} hits ${rangeLabel}` : 'No new hit in this period; the findings are still open' });
  }
  const otherOpen = Object.entries(open?.by_rule ?? {}).filter(([r, n]) => r !== 'data_leak' && n) as [RuleKey, number][];
  if (otherOpen.length) {
    out.push({ key: 'rule-findings', where: 'AI Observability > Rules', tone: 'serious', href: '/ai/observability?tab=rules', action: 'Review', label: 'Open findings from other AI usage rules',
      text: <><b>{plural(otherOpen.reduce((n, [, c]) => n + c, 0), 'open finding')}</b> from other AI usage rules</>,
      detail: otherOpen.map(([r, n]) => `${RULE_LABEL[r] ?? r}: ${n}`).join(' · ') });
  }
  const exposed = d.items.filter((i) => i.exposed);
  if (k.exposed) out.push({ key: 'exposed', where: 'the AI register', tone: 'serious', href: registerHref({ exposed: '1' }), action: 'See them', label: 'AI servers answering on the network',
    text: <><b>{plural(k.exposed, 'AI item')}</b> answer on the network</>, detail: `Other machines can call them: ${names(exposed.map((i) => i.name))}` });
  if (masking === false) out.push({ key: 'masking', where: 'AI Observability > Rules', tone: 'serious', href: '/ai/observability?tab=rules', action: 'Turn on', label: 'Chat text kept without masking',
    text: <>Chat text is kept <b>without masking</b></>, detail: 'Personal data in captured chats stays readable' });
  const unapproved = d.items.filter((i) => i.unapproved);
  const rejected = unapproved.filter((i) => i.approval === 'rejected').length;
  if (k.unapproved) out.push({ key: 'unapproved', where: 'Shadow AI', tone: 'warning', href: '/ai/shadow?view=tools', action: 'Decide', label: 'AI tools not approved',
    text: <><b>{plural(k.unapproved, 'AI tool')}</b> not approved (rejected or not reviewed yet)</>,
    detail: `${rejected.toLocaleString()} rejected · ${(unapproved.length - rejected).toLocaleString()} not reviewed: ${names(unapproved.map((i) => i.name), 2)}` });
  if (d.evaluations?.fail) out.push({ key: 'eval-fail', where: 'LLM evaluations', tone: 'warning', href: '/ai/evaluations?gate=fail', action: 'Open', label: 'Models that failed their evaluation gate',
    text: <><b>{plural(d.evaluations.fail, 'model')}</b> failed their latest evaluation gate</>,
    detail: names((d.evaluations.recent ?? []).filter((x) => x.gate === 'fail').map((x) => x.model)) || 'See the latest runs' });
  const bypassPcs = new Set((bypass?.rows ?? []).map((r) => r.host_id)).size;
  if (bypassPcs) out.push({ key: 'bypass', where: 'AI gateway > Bypassing the gateway', tone: 'warning', href: '/ai/gateway?tab=bypass', action: 'See them', label: 'PCs calling AI providers around the gateway',
    text: <><b>{plural(bypassPcs, 'PC')}</b> call AI providers around the gateway (last 7 days)</>,
    detail: `${names(bypass!.rows.map((r) => r.service_name))} · ${plural(bypass!.programs, 'program')}` });
  const risks = reg?.systems?.risks;
  if (risks?.high_or_critical) out.push({ key: 'ai-risks-high', where: 'AI Systems > Risks', tone: 'serious', href: '/ai/systems?tab=risks', action: 'Review', label: 'High or critical AI risks open',
    text: <><b>{plural(risks.high_or_critical, 'AI risk')}</b> high or critical and still open</>, detail: `${plural(risks.open, 'open AI risk')} in all` });
  if (risks?.past_review) out.push({ key: 'ai-risks-review', where: 'AI Systems > Risks', tone: 'warning', href: '/ai/systems?tab=risks', action: 'Review', label: 'AI risks past their review date',
    text: <><b>{plural(risks.past_review, 'AI risk')}</b> past their review date</>, detail: risks.without_owner ? `${plural(risks.without_owner, 'open risk')} without an owner` : 'Review each one and set the next date' });
  const v = reg?.vendors;
  if (v && (v.review_overdue || v.never_reviewed)) out.push({ key: 'ai-vendors', where: 'AI Vendors', tone: 'warning', href: '/ai/vendors', action: 'Review', label: 'AI vendors to review',
    text: <><b>{plural(v.review_overdue + v.never_reviewed, 'AI vendor')}</b> overdue or never reviewed</>,
    detail: `${v.review_overdue.toLocaleString()} overdue · ${v.never_reviewed.toLocaleString()} never reviewed · ${v.without_dpa.toLocaleString()} without a data agreement` });
  if (d.governance && d.gateway && !d.gateway.routes.length) out.push({ key: 'gateway', where: 'AI gateway > Providers', tone: 'info', href: '/ai/gateway?tab=routes', action: 'Set up', label: 'Set up the AI gateway',
    text: <><b>AI gateway</b> not set up</>, detail: <>Staff reach AI providers with their own keys, outside CAIVA&apos;s guardrails</> });
  if (s && !s.totals.turns && !s.apps.length) out.push({ key: 'usage', where: 'AI Observability > Connect', tone: 'info', href: '/ai/observability?tab=onboarding', action: 'Set up', label: 'Connect AI usage',
    text: <><b>No AI usage</b> read yet</>, detail: <>Connect the CAIVA agent or an app&apos;s telemetry to see who uses AI and how</> });
  return out;
}

export default function AiOverviewPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: aiOverviewKey, queryFn: aiOverview, staleTime: 60_000,
    retry: (n, err) => ![401, 403].includes(status(err)) && n < 3 });
  const d = q.data;
  const gov = !!d?.governance;
  const [range, setRange] = useUrlState<OverviewRange>('range', '30d', RANGE_KEYS, 'replace');
  const [metric, setMetric] = useUrlState<Metric>('metric', 'turns', ['turns', 'tokens', 'cost_usd'], 'replace');
  const sq = useQuery({ queryKey: summaryKey(range as Range), queryFn: () => getSummary(range as Range), enabled: gov, staleTime: 60_000,
    retry: (n, err) => status(err) !== 403 && n < 2 });
  const settings = useQuery({ queryKey: QK.settings, queryFn: getSettings, enabled: gov, staleTime: 300_000, retry: false });
  const bypass = useQuery({ queryKey: ['ai-gateway', 'bypass', '7d'], queryFn: () => getBypass('7d'), enabled: gov, staleTime: 300_000, retry: false });
  const registers = useQuery({ queryKey: registersKey, queryFn: getRegisters, enabled: gov, staleTime: 300_000, retry: false });
  const [pick, setPick] = useUrlState<string>('ai.pick', '');
  const [attn, setAttn] = useUrlState<string>('attn', '');
  const [allHosts, setAllHosts] = useState(false);
  const router = useRouter();
  const [installed, setInstalled] = useUrlState<InstalledTab>('installed', 'trend', INSTALLED_TABS.map((t) => t.value), 'replace');
  const [focusRaw, setFocus] = useUrlState<string>('focus', '');
  const focus = useMemo(() => {
    const at = focusRaw.indexOf(':');
    const dim = focusRaw.slice(0, at) as Dim;
    return at > 0 && Object.hasOwn(DIM_LABEL, dim) ? { dim, value: focusRaw.slice(at + 1) } : null;
  }, [focusRaw]);
  /** a breakdown bar filters the hosts list below (click again to clear) */
  const toggle = (dim: Dim) => (v: string) => setFocus(focus?.dim === dim && focus.value === v ? null : `${dim}:${v}`);
  const [allEvents, setAllEvents] = useState(false);

  const items = useMemo(() => new Map((d?.items ?? []).map((i) => [i.id, i])), [d]);
  const hosts = useMemo(() => {
    if (!d || !focus) return d?.hosts ?? [];
    return d.hosts.map((h) => ({ ...h, item_ids: h.item_ids.filter((id) => { const i = items.get(id); return !!i && matches(i, focus.dim, focus.value); }) }))
      .filter((h) => h.item_ids.length);
  }, [d, focus, items]);
  const catLabels = (keys: string[]) => (d?.by_category ?? []).filter((c) => keys.includes(c.key)).map((c) => c.label ?? c.key).join(',');
  /** per catalogue key, the worst approval of its copies (tools only): the badge in Top apps */
  const approvalOf = useMemo(() => {
    const m = new Map<string, AiApprovalStatus>();
    (d?.items ?? []).filter((i) => i.needs_approval).forEach((i) => {
      const cur = m.get(i.key);
      if (!cur || APPROVAL_RANK.indexOf(i.approval) < APPROVAL_RANK.indexOf(cur)) m.set(i.key, i.approval);
    });
    return m;
  }, [d]);
  const routeItem = (name: string) => (d?.items ?? []).find((i) => i.sources.includes('gateway') && i.name === name)?.id ?? null;
  const rangeLabel = `in the last ${RANGE_OPTIONS.find((r) => r.value === range)?.label ?? range}`;
  const refresh = () => { qc.invalidateQueries({ queryKey: ['ai-inventory'] }); qc.invalidateQueries({ queryKey: ['ai-obs'] }); };

  const header = (
    <PageHeader title="AI Overview" icon={BrainCircuit} showBreadcrumb={false} className="!mb-2"
      subtitle="What needs you, how AI is used across the organization, by whom, at what cost, and whether sensitive data goes into it."
      actions={(
        <>
          {gov && <Segmented label="Time range for usage" value={range} options={RANGE_OPTIONS} onChange={(v) => setRange(v)} />}
          {d && <span className="hidden text-[11px] text-[#94A3B8] lg:inline" title="When the inventory part was computed">as of {fmtWhen(d.as_of)}</span>}
          <button type="button" onClick={refresh} className={BTN} aria-label="Refresh the overview">
            <RefreshCw className={`h-3.5 w-3.5 ${q.isFetching || sq.isFetching ? 'animate-spin' : ''}`} aria-hidden />Refresh
          </button>
          <Link href={registerHref()} className={BTN}><Sparkles className="h-3.5 w-3.5" aria-hidden />AI register</Link>
        </>
      )} />
  );

  if (q.isLoading) return <div className="flex min-h-0 flex-col">{header}<Skeleton /></div>;
  if (q.isError || !d) {
    const forbidden = status(q.error) === 403;
    return (
      <div className="flex min-h-0 flex-col">{header}
        <div role="alert" className="flex flex-wrap items-center gap-2 rounded-[11px] border border-[#F3C7C7] bg-[#FFF7F7] px-3 py-3 text-[12.5px] text-[#B23A3A]">
          <AlertTriangle className="h-4 w-4" aria-hidden />
          {forbidden ? 'You need access to the IT asset inventory to see this overview.' : 'The AI overview could not be loaded.'}
          {!forbidden && <button type="button" onClick={() => q.refetch()} className={BTN}><RefreshCw className="h-3.5 w-3.5" aria-hidden />Try again</button>}
        </div>
      </div>
    );
  }

  const k = d.kpis;
  const s = sq.data;
  const ev = d.evaluations ?? null;
  const gw = d.gateway ?? null;
  const masking = settings.data ? (settings.data.capture_text ? settings.data.pii_mask : true) : null;
  const attention = attentionItems(d, s, masking, bypass.data, rangeLabel, registers.data);
  const attnItem = attention.find((i) => i.key === attn);
  const used = !!s && (s.totals.turns > 0 || s.totals.rule_hits > 0);
  const days = s ? s.days : [];
  const series = s ? seriesOf(s) : null;
  const usageMissing = gov && sq.isError ? 'AI usage could not be read.' : gov && s && !used ? `No AI usage read ${rangeLabel}.` : null;
  const evUsed = !!ev && (ev.models > 0 || ev.recent.length > 0);
  const gwUsed = !!gw && (gw.routes.length > 0 || gw.totals.requests > 0);
  const scrollHosts = () => document.getElementById('ai-hosts')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  const usageHref = `/ai/observability?tab=insights&range=${range}`;
  const trend = trendSince(d.trend);
  const none = sq.isLoading ? 'Loading…' : sq.isError ? 'could not be read' : 'no usage read';

  return (
    <div className="flex min-h-0 flex-col" data-ai-overview>
      {header}
      <OneWindow className="pr-1">
        {!k.items && !used ? (
          <div className="flex flex-col items-center gap-1.5 rounded-[13px] border border-[#E2E5EC] bg-white px-6 py-10 text-center" data-ai-overview-empty>
            <Sparkles className="h-6 w-6 text-[#9cc0dd]" aria-hidden />
            <p className="m-0 text-[13px] font-semibold text-[#0F172A]">No AI found on your assets yet</p>
            <p className="m-0 max-w-[520px] text-[12px] text-[#64748B]">AI tools, model servers and LLMs appear here as the CAIVA agent reports, credentialed scans run, the network probe sweeps and cloud connectors read your accounts.</p>
            <span className="mt-1 flex gap-3 text-[12px] font-semibold"><Link href={registerHref()} className={LINK}>Open the AI register</Link><Link href="/asset-discovery" className={LINK}>Go to discovery</Link></span>
          </div>
        ) : (
          <div className="flex flex-col gap-3 pb-3 pt-0.5">
            {(gov ? !sq.isLoading : true) && <Attention items={attention} onOpen={setAttn} />}

            <section aria-label="Headline figures" className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6" style={{ gridAutoRows: '1fr' }} data-ai-kpis>
              <Kpi n={k.tools.toLocaleString()} label="AI apps" icon={Sparkles} href={registerHref()}
                sub={<>{s ? `${plural(s.totals.apps, 'app')} used ${rangeLabel.replace('in the ', '')}` : 'found on your assets'}{k.items > k.tools ? ` · ${compact(k.items - k.tools)} libraries and runtimes` : ''}</>}
                tip="AI tools found on your assets (model servers, AI apps, coding tools, extensions, cloud AI). Opens the AI register: every AI item with its category, provider, model and where it runs." />
              <Kpi n={k.hosts.toLocaleString()} label="PCs with AI" icon={Server} onClick={scrollHosts}
                sub={s ? `${plural(s.totals.pcs, 'PC')} with AI usage read` : 'assets carrying at least one AI item'}
                tip="Assets with at least one AI item, ranked by AI risk in the hosts list below." />
              {gov && <>
                <Kpi n={s && used ? s.totals.people.toLocaleString() : '—'} label="People using AI" icon={Users} href={`/ai/observability?tab=sessions&range=${range}`}
                  delta={s && used ? <Delta now={s.totals.people} prev={s.previous.people} /> : undefined}
                  sub={s && used ? (s.sessions_without_person ? `${plural(s.sessions_without_person, 'session')} with no person recorded` : `on ${plural(s.totals.pcs, 'PC')}`) : none}
                  tip="Distinct people whose AI chats were read: the PC account that holds them (agent / agentless), else the app's own user id." />
                <Kpi n={s && used ? compact(s.totals.turns) : '—'} label="Prompts" icon={MessagesSquare} href={`/ai/observability?tab=sessions&range=${range}`}
                  delta={s && used ? <Delta now={s.totals.turns} prev={s.previous.turns} /> : undefined}
                  spark={s && used ? <Spark values={days.map((x) => x.turns)} /> : undefined}
                  sub={s && used ? `${plural(s.totals.sessions, 'session')} · ${compact(s.totals.tokens)} tokens` : none}
                  tip="Prompts (turns) people sent to AI apps in the period, with their sessions and tokens." />
                <Kpi n={s && used ? usd(s.totals.cost_usd) : '—'} label="Estimated spend" icon={Coins} href={usageHref}
                  delta={s && used ? <Delta now={s.totals.cost_usd} prev={s.previous.cost_usd} bad="up" /> : undefined}
                  spark={s && used ? <Spark values={days.map((x) => x.cost_usd)} color="#6A54C9" /> : undefined}
                  sub={s && used ? (s.totals.unpriced_turns ? `list price · ${compact(s.totals.unpriced_turns)} prompts have no price` : 'at list price') : none}
                  tip="What the prompts would cost at the providers' list prices (priced models only; a subscription may cost less)." />
                <Kpi n={s ? compact(s.totals.rule_hits) : '—'} label="Rule hits" icon={ShieldAlert} href="/ai/observability?tab=rules"
                  tone={s?.totals.rule_hits ? '#B23A3A' : undefined}
                  delta={s ? <Delta now={s.totals.rule_hits} prev={s.previous.rule_hits} bad="up" /> : undefined}
                  spark={s?.totals.rule_hits ? <Spark values={days.map((x) => x.rule_hits)} color="#B23A3A" /> : undefined}
                  sub={s ? `${plural(s.open_findings.total, 'open finding')} in the register` : none}
                  tip="Times an AI usage rule fired (secret or personal data, a model outside the allow-list, a risky tool, a budget), and the findings still open." />
              </>}
              {!gov && <>
                <Kpi n={k.unapproved.toLocaleString()} label="Not approved" icon={ShieldAlert} tone={k.unapproved ? '#9A6410' : undefined}
                  href="/ai/shadow?view=tools" sub="AI tools rejected or not reviewed: who uses them, where" tip="AI tools whose approval is rejected or not reviewed yet." />
                <Kpi n={k.exposed.toLocaleString()} label="Exposed" icon={AlertTriangle} tone={k.exposed ? '#B23A3A' : undefined}
                  href={registerHref({ exposed: '1' })} sub="AI items whose API listens on the network" tip="Its API listens on a network interface, so other machines can call it." />
              </>}
            </section>

            {gov && (usageMissing ? (
              <div className="flex flex-wrap items-center gap-2 rounded-[13px] border border-dashed border-[#D5DBE3] bg-[#FAFBFC] px-3 py-3 text-[12px] text-[#475569]" data-ai-usage-missing>
                <MessagesSquare className="h-4 w-4 text-[#94A3B8]" aria-hidden />{usageMissing}
                {sq.isError ? <button type="button" onClick={() => sq.refetch()} className={BTN}>Try again</button>
                  : <span>The CAIVA agent reads AI apps&apos; chat history on PCs; apps can also send telemetry. <Link href="/ai/observability?tab=onboarding" className={LINK}>Connect AI usage</Link></span>}
              </div>
            ) : s && series && (
              <>
                <div className="grid grid-cols-1 gap-2 xl:grid-cols-3">
                  <Panel title="AI usage over time" className="xl:col-span-2" bodyHeight={USAGE_H} sub={`${METRIC_LABEL[metric]} per day, per app, ${rangeLabel}`}
                    right={<Segmented label="Measure" value={metric} options={METRICS} onChange={(v) => setMetric(v)} />}>
                    <UsageChart s={s} metric={metric} />
                  </Panel>
                  <Panel title="Models by spend" sub="The model that did most of each prompt's work" bodyHeight={USAGE_H} right={<ViewAll href={usageHref} label="View AI usage by model" />}>
                    <ModelsPanel models={s.models} />
                  </Panel>
                </div>
                <div className="grid grid-cols-1 gap-2 lg:grid-cols-3">
                  <Panel title="Top apps" sub="By prompts, with their approval" right={<ViewAll href={registerHref()} label="View every AI app in the AI register" />}>
                    <TopList label="Top AI apps" empty="No app used in this period." rows={s.apps.slice(0, 8).map((a) => ({
                      key: a.key, mark: appMark(a.key, a.name),
                      title: <>{a.name}<ApprovalBadge status={approvalOf.get(a.key)} /></>,
                      sub: a.turns ? `${plural(a.people, 'person', 'people')} · ${plural(a.pcs, 'PC')} · ${compact(a.tokens)} tokens` : `${compact(a.rule_hits)} rule hits; no prompts read`,
                      value: compact(a.turns), valueSub: a.cost_usd ? usd(a.cost_usd) : a.rule_hits ? `${compact(a.rule_hits)} hits` : undefined,
                      share: a.turns / Math.max(s.apps[0]?.turns ?? 1, 1), bar: series.color(a.key),
                    }))} />
                  </Panel>
                  <Panel title="Top people" sub={`By prompts; ${plural(s.people_total, 'person', 'people')} in all`}
                    right={<ViewAll href={`/ai/observability?tab=sessions&range=${range}`} label="View every AI session" />}>
                    <TopList label="Top people using AI" empty="No person recorded on the sessions read." rows={s.people.map((p) => ({
                      key: p.person, mark: <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-[#E9F1FB] text-[10px] font-bold text-[#2E63A8]" aria-hidden>{p.person.slice(0, 1).toUpperCase()}</span>,
                      title: p.person, sub: `${plural(p.apps, 'app')} · ${plural(p.pcs, 'PC')}${p.rule_hits ? ` · ${compact(p.rule_hits)} rule hits` : ''}`,
                      value: compact(p.turns), valueSub: p.cost_usd ? usd(p.cost_usd) : undefined, share: p.turns / Math.max(s.people[0]?.turns ?? 1, 1), bar: '#2E63A8',
                    }))} foot={s.sessions_without_person ? `${plural(s.sessions_without_person, 'session')} carry no person (the app sends none).` : undefined} />
                  </Panel>
                  <Panel title="Top PCs" sub={`By prompts; ${plural(s.pcs_total, 'PC')} with usage`} right={<ViewAll onClick={scrollHosts} label="Go to hosts by AI risk" />}>
                    <TopList label="Top PCs using AI" empty="No usage linked to a PC in this period." rows={s.pcs.map((p) => ({
                      key: String(p.host_asset_id), mark: <Server className="h-4 w-4 shrink-0 text-[#64748B]" aria-hidden />,
                      title: <Link href={`/assets/${p.host_asset_id}`} className={LINK}>{p.host_name || `Asset #${p.host_asset_id}`}</Link>,
                      sub: `${plural(p.people, 'person', 'people')} · ${plural(p.apps, 'app')}${p.rule_hits ? ` · ${compact(p.rule_hits)} rule hits` : ''}`,
                      value: compact(p.turns), valueSub: p.cost_usd ? usd(p.cost_usd) : undefined, share: p.turns / Math.max(s.pcs[0]?.turns ?? 1, 1), bar: '#0F766E',
                    }))} />
                  </Panel>
                </div>
              </>
            ))}

            <Panel title="What is installed" bodyHeight={INSTALLED_H}
              sub={installed === 'trend' ? `New AI items found each week, items no longer seen, and how many are present${trend.length ? ` (last ${trend.length} weeks)` : ''}`
                : installed === 'category' ? 'AI items per category; click one to list it in the AI register'
                : `AI items per ${DIM_LABEL[installed].toLowerCase()}; click one to filter the hosts below`}
              right={<Segmented label="Show" value={installed} options={INSTALLED_TABS} onChange={(v) => setInstalled(v)} />}>
              {installed === 'trend' && <TrendChart trend={trend} />}
              {installed === 'category' && (
                <Bars label="AI items by category" rows={d.by_category.map((c) => ({ key: c.key, label: c.label, count: c.count }))} color="#6A54C9"
                  onPick={(key) => router.push(registerHref({ category: catLabels([key]) }))} />
              )}
              {installed === 'provider' && (
                <Bars label="AI items by provider" rows={d.by_provider} onPick={toggle('provider')} active={focus?.dim === 'provider' ? focus.value : null}
                  mark={(key) => <BrandLogo kind="ai" id={key} name={key} size={16} decorative />} />
              )}
              {installed === 'family' && (
                <Bars label="Models by family" color="#0EA5E9" rows={d.by_family.map((f) => ({ key: f.key, count: f.count, sub: f.items ? `in ${plural(f.items, 'item')}` : undefined }))}
                  onPick={toggle('family')} active={focus?.dim === 'family' ? focus.value : null}
                  mark={(key) => <BrandLogo kind="model" id={key} name={key} size={16} decorative />} />
              )}
              {installed === 'platform' && (
                <Bars label="AI items by platform" color="#0F766E" rows={d.by_platform} onPick={toggle('platform')} active={focus?.dim === 'platform' ? focus.value : null} />
              )}
              {installed === 'source' && (
                <Bars label="AI items by source" color="#475569" rows={d.by_source.map((x) => ({ ...x, label: SOURCE_LABEL[x.key as AiSource] ?? x.key }))}
                  onPick={toggle('source')} active={focus?.dim === 'source' ? focus.value : null} />
              )}
            </Panel>

            <div className={`grid grid-cols-1 gap-2 ${gov && s && used ? 'xl:grid-cols-3' : ''}`}>
              {gov && s && used && (
                <Panel title="Sensitive data and rule hits" sub="What the AI usage rules caught, and the findings still open" bodyHeight={LOWER_H}
                  right={<ViewAll href="/ai/observability?tab=rules" label="View rules and findings" />}>
                  <RulesPanel s={s} rangeLabel={rangeLabel} />
                </Panel>
              )}
              <Panel id="ai-hosts" title="Hosts by AI risk" className={`scroll-mt-2 ${gov && s && used ? 'xl:col-span-2' : ''}`} bodyHeight={gov && s && used ? LOWER_H : undefined}
                sub={`${d.hosts_total > d.hosts.length && !focus ? `Top ${d.hosts.length.toLocaleString()}` : hosts.length.toLocaleString()} of ${plural(d.hosts_total, 'host')}; a host opens its asset, a tool its details`}
                right={focus && (
                  <button type="button" onClick={() => setFocus(null)} className={`${BTN} mr-6 border-[#005B96] bg-[#EFF5FA] text-[#005B96]`} aria-label={`Clear the ${DIM_LABEL[focus.dim]} filter`}>
                    {DIM_LABEL[focus.dim]}: {focus.dim === 'source' ? SOURCE_LABEL[focus.value as AiSource] ?? focus.value : focus.value}<X className="h-3 w-3" aria-hidden />
                  </button>
                )}>
                {hosts.length ? (
                  <>
                    <HostsTable hosts={hosts} items={items} onOpen={(id) => setPick(id)} limit={allHosts ? hosts.length : HOSTS_SHOWN} />
                    {hosts.length > HOSTS_SHOWN && (
                      <button type="button" onClick={() => setAllHosts((v) => !v)} className={`mt-1.5 cursor-pointer border-0 bg-transparent p-0 text-[11.5px] font-semibold ${LINK}`}>
                        {allHosts ? `Show the top ${HOSTS_SHOWN} only` : `Show all ${hosts.length.toLocaleString()} hosts`}
                      </button>
                    )}
                  </>
                ) : <PanelEmpty>{focus ? 'No host has AI matching this filter.' : 'No AI on a host: only gateway routes so far.'}</PanelEmpty>}
              </Panel>
            </div>

            {gov && (!evUsed || !gwUsed) && (
              <p className="m-0 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-[11px] border border-dashed border-[#D5DBE3] bg-[#FAFBFC] px-3 py-2 text-[12px] text-[#475569]" data-ai-not-set-up>
                <span className="text-[10.5px] font-bold uppercase tracking-[.05em] text-[#64748B]">Not set up yet</span>
                {!evUsed && <Link href="/ai/evaluations" className={LINK}>LLM evaluations: test a model before staff use it →</Link>}
                {!gwUsed && <Link href="/ai/gateway?tab=routes" className={LINK}>AI gateway: give staff CAIVA keys in front of the providers →</Link>}
              </p>
            )}
            <div className={`grid grid-cols-1 gap-2 ${[evUsed, gwUsed].filter(Boolean).length === 2 ? 'lg:grid-cols-3' : [evUsed, gwUsed].some(Boolean) ? 'lg:grid-cols-2' : ''}`}>
              {gov && evUsed && (
                <Panel title="LLM evaluations" sub="Quality gates of the latest run per model" bodyHeight={LOWER_H} right={<ViewAll href="/ai/evaluations" label="View all LLM evaluations" />}>
                  <EvaluationsPanel e={ev} />
                </Panel>
              )}
              {gov && gwUsed && (
                <Panel title="AI gateway, last 7 days" sub={gw?.thresholds ? `Route health from the last ${gw.thresholds.window_minutes} minutes of traffic` : 'Requests, tokens, cost and route health'}
                  bodyHeight={LOWER_H} right={<ViewAll href="/ai/gateway?range=7d" label="View the AI gateway overview" />}>
                  <GatewayPanel g={gw} routeItem={routeItem} onOpen={(id) => setPick(id)} />
                </Panel>
              )}
              <Panel title="Recent AI events" bodyHeight={evUsed || gwUsed ? LOWER_H : 200}
                sub={`New AI items, exposures, new models${gov ? ' and failed evaluations' : ''}, newest first`}
                right={d.events?.length ? <ViewAll onClick={() => setAllEvents(true)} label={`View all ${d.events.length} recent AI events`} /> : undefined}>
                <EventsList events={d.events} onOpen={(id) => setPick(id)} known={(id) => items.has(id)} />
              </Panel>
            </div>
          </div>
        )}
      </OneWindow>
      {allEvents && (
        <RightSlidePanel isOpen onClose={() => setAllEvents(false)} width="w-full max-w-xl" title="Recent AI events"
          subtitle={`The latest ${plural(d.events?.length ?? 0, 'event')}, newest first`}>
          <EventsList events={d.events} onOpen={(id) => { setAllEvents(false); setPick(id); }} known={(id) => items.has(id)} />
        </RightSlidePanel>
      )}
      {attnItem && <AttentionDrawer item={attnItem} d={d} bypass={bypass.data} onClose={() => setAttn(null)} onOpenItem={(id) => { setAttn(null); setPick(id); }} />}
      {pick && <ItemDrawer id={pick} onClose={() => setPick(null)} />}
    </div>
  );
}
