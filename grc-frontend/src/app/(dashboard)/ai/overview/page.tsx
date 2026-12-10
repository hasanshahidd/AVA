'use client';

export const dynamic = 'force-dynamic';

/*
 * AI Governance > AI Overview (plan §8.26): every AI tool, runtime, model and LLM across all assets in one view.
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
  type AiOverviewItem, type AiSource,
} from '../../assets/_ai/aiApi';
import { Bars, EvaluationsPanel, EventsList, GatewayPanel, HostsTable, Kpi, LINK, Panel, PanelEmpty, TrendChart } from './_parts';
import { BrandLogo } from '@/components/ui/BrandLogo';

const HOSTS_SHOWN = 12;
const BTN = `inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] no-underline hover:bg-[#F6F7FB] ${focusRing}`;
type Dim = 'provider' | 'family' | 'platform' | 'source';
const DIM_LABEL: Record<Dim, string> = { provider: 'Provider', family: 'Model family', platform: 'Where it runs', source: 'Found by' };
const matches = (i: AiOverviewItem, dim: Dim, v: string) =>
  dim === 'provider' ? (i.provider ?? 'Various / unknown') === v : dim === 'family' ? i.families.includes(v)
    : dim === 'platform' ? i.platform === v : i.sources.includes(v as AiSource);

function Skeleton() {
  return (
    <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading the AI and LLM overview">
      <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(118px, 1fr))' }}>
        {Array.from({ length: 12 }, (_, i) => <div key={i} className="h-[58px] animate-pulse rounded-[11px] bg-[#EEF1F5]" />)}
      </div>
      <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(290px, 1fr))' }}>
        {Array.from({ length: 4 }, (_, i) => <div key={i} className="h-[170px] animate-pulse rounded-[13px] bg-[#EEF1F5]" />)}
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

  const k = d.kpis;
  const gov = d.governance;
  const ev = d.evaluations ?? null;
  const gw = d.gateway ?? null;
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
          <div className="flex flex-col gap-2 pb-3">
            <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(148px, 1fr))', gridAutoRows: '1fr' }} data-ai-kpis>
              <Kpi n={k.items.toLocaleString()} label="AI items" icon={Sparkles} sub={`${k.hosts.toLocaleString()} host${k.hosts === 1 ? '' : 's'} with AI`} href={registerHref()}
                tip="Every AI tool, runtime, library, model and gateway route found (AI items only: never added to asset totals)." />
              <Kpi n={k.tools.toLocaleString()} label="AI tools" icon={Wrench} sub="apps people chose to use" href={registerHref(toolLabels ? { category: toolLabels } : {})}
                tip="Model servers, AI apps, coding tools, extensions and cloud AI services: the items an approval decision applies to." />
              <Kpi n={k.with_models.toLocaleString()} label="With LLMs / models" icon={Cpu} sub={`${k.models.toLocaleString()} distinct model${k.models === 1 ? '' : 's'}`} href={registerHref({ has_models: '1' })}
                tip="AI items that hold or serve at least one model; the line below counts the distinct model names among them." />
              <Kpi n={k.hosts.toLocaleString()} label="Hosts with AI" icon={Server} sub="ranked by AI risk below" onClick={() => document.getElementById('ai-hosts')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
                tip="Assets carrying at least one AI item." />
              <Kpi n={k.exposed.toLocaleString()} label="Exposed" icon={Radio} tone={k.exposed ? '#B23A3A' : undefined} sub="reachable from the network" href={registerHref({ exposed: '1' })}
                tip="Its API listens on a network interface, so other machines can call it." />
              <Kpi n={k.unapproved.toLocaleString()} label="Not approved" icon={ShieldAlert} tone={k.unapproved ? '#9A6410' : undefined} sub="rejected or not reviewed" href={registerHref({ unapproved: '1' })}
                tip="Tools and code SDKs nobody approved yet, or that were rejected." />
              <Kpi n={k.high_risk.toLocaleString()} label="High risk" icon={Gauge} tone={k.high_risk ? '#A4511F' : undefined} sub="AI risk 50 or more" href={registerHref({ risk_band: 'Elevated,Severe' })}
                tip="Items in the Elevated or Severe band of the AI risk score (same bands as Risk Posture)." />
              <Kpi n={k.cloud.toLocaleString()} label="Cloud AI services" icon={Cloud} sub="read by cloud connectors" href={registerHref({ category: catLabels(['cloud_ai_service', 'cloud_ai_platform']) || 'Cloud AI service,Cloud AI platform' })}
                tip="Azure OpenAI / Foundry, Bedrock, SageMaker and Vertex AI found in your cloud accounts." />
              {gov && <Kpi n={ev ? <>{compact(ev.pass)}<span className="text-[#CBD5E1]"> / </span><span style={{ color: ev.fail ? '#B23A3A' : undefined }}>{compact(ev.fail)}</span></> : '—'}
                label="Evaluations pass / fail" icon={FlaskConical} sub={ev ? `${ev.models.toLocaleString()} model${ev.models === 1 ? '' : 's'} evaluated` : 'not available'}
                href={ev?.fail ? '/ai/evaluations?gate=fail' : '/ai/evaluations'} tip="The latest completed LLM evaluation of each model: its quality gate passed or failed." />}
              {gov && <Kpi n={gw ? compact(gw.totals.requests) : '—'} label="Gateway requests" icon={Network} sub="last 7 days" href="/ai/gateway?range=7d"
                tip="Calls your apps made through the CAIVA AI gateway in the last 7 days." />}
              {gov && <Kpi n={gw ? compact(gw.totals.tokens_in + gw.totals.tokens_out) : '—'} label="Gateway tokens" icon={Cpu} sub={gw ? `${compact(gw.totals.tokens_in)} in · ${compact(gw.totals.tokens_out)} out` : 'last 7 days'}
                href="/ai/gateway?range=7d&metric=tokens" tip="Prompt and reply tokens through the gateway in the last 7 days." />}
              {gov && <Kpi n={gw ? usd(gw.totals.cost_usd) : '—'} label="Gateway cost" icon={Coins} sub={gw?.totals.unpriced_requests ? `${gw.totals.unpriced_requests} calls unpriced` : 'last 7 days'}
                href="/ai/gateway?range=7d&metric=cost" tip="Cost of gateway calls in the last 7 days, from the model price table (calls to unpriced models are not in it)." />}
            </div>

            <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(290px, 1fr))' }}>
              <Panel title="By category" sub="Click a category to list it in the AI register">
                <Bars label="AI items by category" rows={d.by_category.map((c) => ({ key: c.key, label: c.label, count: c.count }))} color="#6A54C9"
                  onPick={(key) => router.push(registerHref({ category: catLabels([key]) }))} />
              </Panel>
              <Panel title="Found over time" sub={`AI items found per week, and present, last ${d.trend.length} weeks`}>
                <TrendChart trend={d.trend} />
              </Panel>
              <Panel title="By provider" sub="Click to filter the hosts below">
                <Bars label="AI items by provider" rows={d.by_provider} onPick={toggle('provider')} active={focus?.dim === 'provider' ? focus.value : null}
                  mark={(k) => <BrandLogo kind="ai" id={k} name={k} size={16} decorative />} />
              </Panel>
              <Panel title="By model family" sub="Distinct models per family; click to filter the hosts below">
                <Bars label="Models by family" color="#0EA5E9" rows={d.by_family.map((f) => ({ key: f.key, count: f.count, sub: f.items ? `in ${f.items}` : undefined }))}
                  onPick={toggle('family')} active={focus?.dim === 'family' ? focus.value : null}
                  mark={(k) => <BrandLogo kind="model" id={k} name={k} size={16} decorative />} />
              </Panel>
              <Panel title="Where it runs" sub="Operating system or platform; click to filter">
                <Bars label="AI items by platform" color="#0F766E" rows={d.by_platform} onPick={toggle('platform')} active={focus?.dim === 'platform' ? focus.value : null} />
              </Panel>
              <Panel title="Found by" sub="Agent, scan, probe, identity, cloud, code or gateway; click to filter">
                <Bars label="AI items by source" color="#475569" rows={d.by_source.map((s) => ({ ...s, label: SOURCE_LABEL[s.key as AiSource] ?? s.key }))}
                  onPick={toggle('source')} active={focus?.dim === 'source' ? focus.value : null} />
              </Panel>
            </div>

            <Panel id="ai-hosts" title="Hosts by AI risk" className="scroll-mt-2"
              sub={`${capped && !focus ? `Top ${d.hosts.length.toLocaleString()}` : hosts.length.toLocaleString()} of ${d.hosts_total.toLocaleString()} host${d.hosts_total === 1 ? '' : 's'}; a host opens its asset, a tool its details`}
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

            <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(290px, 1fr))' }}>
              {gov && (
                <Panel title="LLM evaluations" right={<Link href="/ai/evaluations" className={`text-[11.5px] font-semibold ${LINK}`}>Open</Link>}>
                  <EvaluationsPanel e={ev} />
                </Panel>
              )}
              {gov && (
                <Panel title="AI gateway, last 7 days" sub={gw?.thresholds ? `Health from the last ${gw.thresholds.window_minutes} minutes of traffic` : undefined}
                  right={<Link href="/ai/gateway" className={`text-[11.5px] font-semibold ${LINK}`}>Open</Link>}>
                  <GatewayPanel g={gw} routeItem={routeItem} onOpen={(id) => setPick(id)} />
                </Panel>
              )}
              <Panel title="Recent AI events" sub="New tools, exposures, new models and failed evaluations">
                <EventsList events={d.events} onOpen={(id) => setPick(id)} known={(id) => items.has(id)} />
              </Panel>
            </div>
          </div>
        )}
      </OneWindow>
      {pick && <ItemDrawer id={pick} onClose={() => setPick(null)} />}
    </div>
  );
}
