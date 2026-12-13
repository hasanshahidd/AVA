'use client';

export const dynamic = 'force-dynamic';

/*
 * AI Governance > AI Overview (plan §8.26): every AI tool, runtime, model and LLM across all assets in one view.
 * KPIs come in two groups: Inventory (what is found) and, with AI governance, Usage and controls (evaluations, gateway).
 * Data: GET /ai-inventory/overview (assets:asset_inventory:view, like the register; the evaluation and gateway parts
 * come only with assets:ai_governance:view and their KPIs / panels hide without it). Every KPI opens the AI register pre-filtered
 * (/assets?tab=ai&c.aireg.*, so the list equals the number) or its own page; provider / model family / platform /
 * source bars filter the hosts list here; a tool opens the AI item drawer in place (?ai.pick=<id>), a host its asset.
 * Counting rule: AI items are counted as AI items only, never added to asset totals.
 */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle, BrainCircuit, Cloud, Coins, Cpu, FlaskConical, Network, Radio, RefreshCw, Server, ShieldAlert, Sparkles,
  Gauge, Wrench, X,
} from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { PageHeader } from '@/components/ui/PageHeader';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { usePermissions } from '@/hooks/usePermissions';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing } from '@/lib/interactive/tokens';
import { AiAssetPanel } from '../../assets/_ai/AiAssetPanel';
import { compact, usd } from '../../assets/_ai/AiActivity';
import {
  aiItem, aiItemKey, aiOverview, aiOverviewKey, catLabel, fmtWhen, isGatewayRow, registerHref, SOURCE_LABEL,
  type AiOverview, type AiOverviewItem, type AiSource,
} from '../../assets/_ai/aiApi';
import {
  Bars, EvaluationsPanel, EventsList, GatewayPanel, HostsTable, Kpi, KpiGroup, LINK, Panel, PanelEmpty, TrendChart, trendSince, ViewAll,
} from './_parts';
import { BrandLogo } from '@/components/ui/BrandLogo';

const HOSTS_SHOWN = 12;
const CHART_H = 196;     // every breakdown card's body: one row of charts lines up
const TREND_H = 230;     // the trend chart has its own full-width row: readable bars and week labels
const LOWER_H = 264;     // evaluations / gateway / events: fixed height, the content scrolls inside
/** the API's KPIs, plus the model split it sends (models = held or served by AI items, or seen in their AI usage) */
type Kpis = AiOverview['kpis'] & { models_on_items?: number; models_in_use?: number };
const BTN = `inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] no-underline hover:bg-[#F6F7FB] ${focusRing}`;
type Dim = 'provider' | 'family' | 'platform' | 'source';
const DIM_LABEL: Record<Dim, string> = { provider: 'Provider', family: 'Model family', platform: 'Where it runs', source: 'Found by' };
const matches = (i: AiOverviewItem, dim: Dim, v: string) =>
  dim === 'provider' ? (i.provider ?? 'Various / unknown') === v : dim === 'family' ? i.families.includes(v)
    : dim === 'platform' ? i.platform === v : i.sources.includes(v as AiSource);

function Skeleton() {
  return (
    <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading the AI and LLM overview">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {Array.from({ length: 8 }, (_, i) => <div key={i} className="h-[92px] animate-pulse rounded-[11px] bg-[#EEF1F5]" />)}
      </div>
      <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-3">
        {Array.from({ length: 6 }, (_, i) => <div key={i} className="h-[240px] animate-pulse rounded-[13px] bg-[#EEF1F5]" />)}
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

export default function AiOverviewPage() {
  const qc = useQueryClient();
  const router = useRouter();
  const q = useQuery({ queryKey: aiOverviewKey, queryFn: aiOverview, staleTime: 60_000,
    retry: (n, err) => ![401, 403].includes((err as { response?: { status?: number } })?.response?.status ?? 0) && n < 3 });
  const d = q.data;
  const [pick, setPick] = useUrlState<string>('ai.pick', '');
  const [focusRaw, setFocus] = useUrlState<string>('focus', '');
  const [allHosts, setAllHosts] = useState(false);
  const [allEvents, setAllEvents] = useState(false);
  const focus = useMemo(() => {
    const at = focusRaw.indexOf(':');
    const dim = focusRaw.slice(0, at) as Dim;
    return at > 0 && Object.hasOwn(DIM_LABEL, dim) ? { dim, value: focusRaw.slice(at + 1) } : null;
  }, [focusRaw]);
  const toggle = (dim: Dim) => (v: string) => setFocus(focus?.dim === dim && focus.value === v ? null : `${dim}:${v}`);

  const items = useMemo(() => new Map((d?.items ?? []).map((i) => [i.id, i])), [d]);
  const hosts = useMemo(() => {
    if (!d || !focus) return d?.hosts ?? [];
    return d.hosts.map((h) => ({ ...h, item_ids: h.item_ids.filter((id) => { const i = items.get(id); return !!i && matches(i, focus.dim, focus.value); }) }))
      .filter((h) => h.item_ids.length);
  }, [d, focus, items]);
  const catLabels = (keys: string[]) => (d?.by_category ?? []).filter((c) => keys.includes(c.key)).map((c) => c.label ?? c.key).join(',');
  const toolLabels = (d?.tool_categories ?? []).map((c) => c.label).join(',');
  const routeItem = (name: string) => (d?.items ?? []).find((i) => i.sources.includes('gateway') && i.name === name)?.id ?? null;
  const forbidden = (q.error as { response?: { status?: number } } | null)?.response?.status === 403;
  const capped = !!d && d.hosts_total > d.hosts.length;   // the API returns the top hosts only

  const header = (
    <PageHeader title="AI Overview" icon={BrainCircuit} showBreadcrumb={false} className="!mb-2"
      subtitle="AI tools, model servers, LLMs and cloud AI across your assets: risk, approval, evaluations and gateway use."
      actions={(
        <>
          {d && <span className="hidden text-[11px] text-[#94A3B8] md:inline" title="When this overview was computed">as of {fmtWhen(d.as_of)}</span>}
          <button type="button" onClick={() => qc.invalidateQueries({ queryKey: ['ai-inventory'] })} className={BTN} aria-label="Refresh the overview">
            <RefreshCw className={`h-3.5 w-3.5 ${q.isFetching ? 'animate-spin' : ''}`} aria-hidden />Refresh
          </button>
          <Link href={registerHref()} className={BTN}><Sparkles className="h-3.5 w-3.5" aria-hidden />AI register</Link>
        </>
      )} />
  );

  if (q.isLoading) return <div className="flex min-h-0 flex-col">{header}<Skeleton /></div>;
  if (q.isError || !d) {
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

  const k: Kpis = d.kpis;
  const gov = d.governance;
  const ev = d.evaluations ?? null;
  const gw = d.gateway ?? null;
  const trend = trendSince(d.trend);
  const usedModels = k.models_in_use ?? 0;
  const ownModels = k.models_on_items ?? k.models;
  const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
  return (
    <div className="flex min-h-0 flex-col" data-ai-overview>
      {header}
      <OneWindow className="pr-1">
        {!k.items ? (
          <div className="flex flex-col items-center gap-1.5 rounded-[13px] border border-[#E2E5EC] bg-white px-6 py-10 text-center" data-ai-overview-empty>
            <Sparkles className="h-6 w-6 text-[#9cc0dd]" aria-hidden />
            <p className="m-0 text-[13px] font-semibold text-[#0F172A]">No AI found on your assets yet</p>
            <p className="m-0 max-w-[520px] text-[12px] text-[#64748B]">AI tools, model servers and LLMs appear here as the CAIVA agent reports, credentialed scans run, the network probe sweeps and cloud connectors read your accounts.</p>
            <span className="mt-1 flex gap-3 text-[12px] font-semibold"><Link href={registerHref()} className={LINK}>Open the AI register</Link><Link href="/asset-discovery" className={LINK}>Go to discovery</Link></span>
          </div>
        ) : (
          <div className="flex flex-col gap-3 pb-3 pt-0.5">
            <div className={`grid gap-3 ${gov ? '2xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]' : ''}`}>
              {/* only numbers someone acts on: a feature not in use shows as one "not set up" card, never a row of zeros */}
              <KpiGroup id="ai-kpi-inventory" title="Inventory" sub="AI found on your assets; each number opens its list" cols="grid-cols-2 sm:grid-cols-3">
                <Kpi n={k.items.toLocaleString()} label="AI items" icon={Sparkles} href={registerHref()}
                  sub={`${plural(k.tools, 'tool')} people chose · ${(k.items - k.tools).toLocaleString()} libraries, runtimes and others`}
                  tip="Every AI item found that is still present (AI items only: never added to asset totals). Tools: model servers, AI apps, coding tools, extensions and cloud AI services, where an approval decision applies." />
                <Kpi n={k.hosts.toLocaleString()} label="Hosts with AI" icon={Server} sub="assets carrying at least one AI item"
                  onClick={() => document.getElementById('ai-hosts')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
                  tip="Assets with at least one AI item, ranked by AI risk in the hosts list below." />
                {k.models > 0 && <Kpi n={k.models.toLocaleString()} label="Models" icon={Cpu}
                  sub={`${ownModels.toLocaleString()} held or served by AI items · ${usedModels.toLocaleString()} used in AI chats`}
                  href={usedModels ? '/ai/observability?tab=insights&range=90d' : registerHref({ has_models: '1' })}
                  tip={`Distinct model names: those an AI item holds, serves or routes (${ownModels}, the register's "Has models" list), plus those seen in the AI usage of AI items (${usedModels}, AI Observability; tokens and cost by model there).`} />}
                <Kpi n={k.exposed.toLocaleString()} label="Exposed" icon={Radio} tone={k.exposed ? '#B23A3A' : undefined} sub="AI items whose API listens on the network"
                  href={registerHref({ exposed: '1' })} tip="Its API listens on a network interface (not only this machine), so other machines can call it." />
                <Kpi n={k.unapproved.toLocaleString()} label="Not approved" icon={ShieldAlert} tone={k.unapproved ? '#9A6410' : undefined}
                  sub="AI tools and code SDKs rejected or not reviewed" href={registerHref({ unapproved: '1' })}
                  tip="AI tools and code SDKs whose approval is rejected or not reviewed yet (approved and approved-with-conditions are not counted)." />
                <Kpi n={k.high_risk.toLocaleString()} label="High risk" icon={Gauge} tone={k.high_risk ? '#A4511F' : undefined} sub="AI risk score 50 or more"
                  href={registerHref({ risk_band: 'Elevated,Severe' })} tip="Items in the Elevated or Severe band of the AI risk score (same bands as Risk Posture)." />
                {k.cloud > 0 && <Kpi n={k.cloud.toLocaleString()} label="Cloud AI services" icon={Cloud} sub="found in cloud accounts by cloud connectors"
                  href={registerHref({ category: catLabels(['cloud_ai_service', 'cloud_ai_platform']) || 'Cloud AI service,Cloud AI platform' })}
                  tip="Azure OpenAI / Foundry, Bedrock, SageMaker and Vertex AI read from your cloud accounts by the cloud connectors." />}
              </KpiGroup>
              {gov && (() => {
                const evUsed = !!ev && ev.pass + ev.fail > 0;
                const gwUsed = !!gw && gw.totals.requests > 0;
                return (
                  <KpiGroup id="ai-kpi-usage" title="Usage and controls" sub="LLM evaluations and the CAIVA AI gateway" cols="grid-cols-2 2xl:grid-cols-1">
                    {evUsed && <Kpi n={<>{compact(ev.pass)}<span className="text-[#CBD5E1]"> / </span><span style={{ color: ev.fail ? '#B23A3A' : undefined }}>{compact(ev.fail)}</span></>}
                      label="Evaluations pass / fail" icon={FlaskConical} sub={`latest run of ${plural(ev.models, 'model')}`}
                      href={ev.fail ? '/ai/evaluations?gate=fail' : '/ai/evaluations'} tip="The latest completed LLM evaluation of each model: its quality gate passed or failed." />}
                    {gwUsed && <Kpi n={compact(gw.totals.requests)} label="Gateway requests" icon={Network}
                      sub={`last 7 days · ${usd(gw.totals.cost_usd)} · ${compact(gw.totals.tokens_in + gw.totals.tokens_out)} tokens`}
                      href="/ai/gateway?range=7d" tip="Calls your apps made through the CAIVA AI gateway in the last 7 days, their cost (priced models only) and tokens." />}
                    {(!evUsed || !gwUsed) && (
                      <div className="flex flex-col justify-center gap-1 rounded-[11px] border border-dashed border-[#D5DBE3] bg-[#FAFBFC] px-3 py-2 text-[12px] text-[#475569]" data-ai-kpi-not-set-up>
                        <span className="text-[10.5px] font-bold uppercase tracking-[.05em] text-[#64748B]">Not set up yet</span>
                        {!evUsed && <Link href="/ai/evaluations" className={LINK}>LLM evaluations: test a model →</Link>}
                        {!gwUsed && <Link href="/ai/gateway" className={LINK}>AI gateway: route your apps through it →</Link>}
                      </div>
                    )}
                  </KpiGroup>
                );
              })()}
            </div>

            <section aria-labelledby="ai-breakdowns" className="flex flex-col gap-1.5">
              <h2 id="ai-breakdowns" className="m-0 px-0.5 text-[12px] font-bold uppercase tracking-[.05em] text-[#334155]">Breakdowns</h2>
              <Panel title="Found over time" bodyHeight={TREND_H}
                sub={`New AI items found each week, items no longer seen, and how many are present${trend.length ? ` (last ${trend.length} weeks)` : ''}`}>
                <TrendChart trend={trend} />
              </Panel>
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-3">
                <Panel title="By category" sub="AI items per category; click one to list it in the AI register" bodyHeight={CHART_H}>
                  <Bars label="AI items by category" rows={d.by_category.map((c) => ({ key: c.key, label: c.label, count: c.count }))} color="#6A54C9"
                    onPick={(key) => router.push(registerHref({ category: catLabels([key]) }))} />
                </Panel>
                <Panel title="By provider" sub="AI items per vendor; click to filter the hosts below" bodyHeight={CHART_H}>
                  <Bars label="AI items by provider" rows={d.by_provider} onPick={toggle('provider')} active={focus?.dim === 'provider' ? focus.value : null}
                    mark={(key) => <BrandLogo kind="ai" id={key} name={key} size={16} decorative />} />
                </Panel>
                <Panel title="By model family" sub="Distinct models held, served or used by AI items; click to filter the hosts below" bodyHeight={CHART_H}>
                  <Bars label="Models by family" color="#0EA5E9" rows={d.by_family.map((f) => ({ key: f.key, count: f.count, sub: f.items ? `in ${plural(f.items, 'item')}` : undefined }))}
                    onPick={toggle('family')} active={focus?.dim === 'family' ? focus.value : null}
                    mark={(key) => <BrandLogo kind="model" id={key} name={key} size={16} decorative />} />
                </Panel>
                <Panel title="Where it runs" sub="AI items per operating system or platform; click to filter" bodyHeight={CHART_H}>
                  <Bars label="AI items by platform" color="#0F766E" rows={d.by_platform} onPick={toggle('platform')} active={focus?.dim === 'platform' ? focus.value : null} />
                </Panel>
                <Panel title="Found by" sub="AI items per collector (one item can have several); click to filter" bodyHeight={CHART_H}>
                  <Bars label="AI items by source" color="#475569" rows={d.by_source.map((s) => ({ ...s, label: SOURCE_LABEL[s.key as AiSource] ?? s.key }))}
                    onPick={toggle('source')} active={focus?.dim === 'source' ? focus.value : null} />
                </Panel>
              </div>
            </section>

            <Panel id="ai-hosts" title="Hosts by AI risk" className="scroll-mt-2"
              sub={`${capped && !focus ? `Top ${d.hosts.length.toLocaleString()}` : hosts.length.toLocaleString()} of ${plural(d.hosts_total, 'host')}; a host opens its asset, a tool its details`}
              right={focus && (
                <button type="button" onClick={() => setFocus(null)} className={`${BTN} border-[#005B96] bg-[#EFF5FA] text-[#005B96]`} aria-label={`Clear the ${DIM_LABEL[focus.dim]} filter`}>
                  {DIM_LABEL[focus.dim]}: {focus.dim === 'source' ? SOURCE_LABEL[focus.value as AiSource] ?? focus.value : focus.value}<X className="h-3 w-3" aria-hidden />
                </button>
              )}>
              {hosts.length ? (
                <>
                  <HostsTable hosts={hosts} items={items} onOpen={(id) => setPick(id)} limit={allHosts ? hosts.length : HOSTS_SHOWN} />
                  {hosts.length > HOSTS_SHOWN && (
                    <button type="button" onClick={() => setAllHosts((v) => !v)} className={`mt-1.5 cursor-pointer border-0 bg-transparent p-0 text-[11.5px] font-semibold ${LINK}`}>
                      {allHosts ? `Show the top ${HOSTS_SHOWN} only`
                        : capped ? `Show the top ${hosts.length.toLocaleString()} of ${d.hosts_total.toLocaleString()} hosts`
                        : `Show all ${hosts.length.toLocaleString()} hosts`}
                    </button>
                  )}
                </>
              ) : <PanelEmpty>{focus ? 'No host has AI matching this filter.' : 'No AI on a host: only gateway routes so far.'}</PanelEmpty>}
            </Panel>

            <div className={`grid grid-cols-1 gap-2 ${gov ? 'lg:grid-cols-3' : ''}`}>
              {gov && (
                <Panel title="LLM evaluations" sub="Quality gates of the latest run per model" bodyHeight={LOWER_H}
                  right={<ViewAll href="/ai/evaluations" label="View all LLM evaluations" />}>
                  <EvaluationsPanel e={ev} />
                </Panel>
              )}
              {gov && (
                <Panel title="AI gateway, last 7 days" sub={gw?.thresholds ? `Route health from the last ${gw.thresholds.window_minutes} minutes of traffic` : 'Requests, tokens, cost and route health'}
                  bodyHeight={LOWER_H} right={<ViewAll href="/ai/gateway?range=7d" label="View the AI gateway overview" />}>
                  <GatewayPanel g={gw} routeItem={routeItem} onOpen={(id) => setPick(id)} />
                </Panel>
              )}
              <Panel title="Recent AI events" bodyHeight={LOWER_H}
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
      {pick && <ItemDrawer id={pick} onClose={() => setPick(null)} />}
    </div>
  );
}
