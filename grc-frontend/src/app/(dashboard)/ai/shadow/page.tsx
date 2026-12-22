'use client';

export const dynamic = 'force-dynamic';

/*
 * AI Governance > Shadow AI: AI used without IT's approval. Shadow = a tool not reviewed yet, or a rejected tool still
 * seen after it was rejected (shown first, in red). Every place AI is seen counts: desktop apps, browser websites,
 * browser extensions, AI keys on PCs and the bank's network (connectors). Approve / Reject = the one AI approval list
 * (AiApprovalDialog, POST /ai-inventory/approvals), so one decision covers every place a tool is seen.
 * Data: GET /ai-inventory/shadow (backend ai_inventory/shadow.py), needs assets:ai_governance:view.
 */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, EyeOff, RefreshCw, Search, ShieldAlert, Sparkles, Users, Monitor, Flame, X } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { PageHeader } from '@/components/ui/PageHeader';
import { Segmented } from '@/components/ai/ui';
import { usePermissions } from '@/hooks/usePermissions';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing } from '@/lib/interactive/tokens';
import { AiApprovalDialog, type AiApprovalTarget } from '../../assets/_ai/AiApprovalDialog';
import { SoftwareEnforceDialog, type SoftwareEnforceDialogProps } from '../../assets/_enforce/SoftwareEnforce';
import { downloadBlockList, fmtWhen, type AiApprovalStatus } from '../../assets/_ai/aiApi';
import { Kpi, Panel } from '../overview/_parts';
import { getShadow, shadowKey, WHERE, type Risk, type ShadowRow, type Where } from './_api';
import { GroupTable, RISK_ORDER, ToolsTable, TrendBars, UsesTable, WhereFilter, type Group } from './_parts';
import { SensitiveDepartments, ShadowSources } from './_settings';

const RANGES = [{ value: '7', label: '7 days' }, { value: '30', label: '30 days' }, { value: '90', label: '90 days' }] as const;
const VIEWS = [{ value: 'tools', label: 'By tool' }, { value: 'people', label: 'By person' }, { value: 'pcs', label: 'By PC' },
  { value: 'departments', label: 'By department' }, { value: 'uses', label: 'Every use' }] as const;
type View = (typeof VIEWS)[number]['value'];
const STATUS = [{ value: 'all', label: 'All' }, { value: 'rule_broken', label: 'Rejected, still used' }, { value: 'rejected', label: 'Rejected' },
  { value: 'unreviewed', label: 'Not reviewed' }] as const;
type StatusF = (typeof STATUS)[number]['value'];
const LINK = 'font-semibold text-[#005B96] hover:underline';
const BTN = `inline-flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-[7px] border border-[#D5DBE3] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB] ${focusRing}`;
const worst = (rs: Risk[]) => RISK_ORDER.find((r) => rs.includes(r)) ?? 'low';
const statusOf = (e: unknown) => (e as { response?: { status?: number } } | null)?.response?.status ?? 0;

/** Rows grouped by person / PC / department (client side; the server sends every use). */
function groupBy(rows: ShadowRow[], view: View): Group[] {
  const id = (r: ShadowRow) => view === 'people' ? (r.user ?? '') : view === 'pcs' ? String(r.host_id ?? '') : (r.department ?? '');
  const by = new Map<string, ShadowRow[]>();
  rows.forEach((r) => { const k = id(r); if (k) by.set(k, [...(by.get(k) ?? []), r]); });
  return Array.from(by, ([k, rs]) => ({
    id: k, label: view === 'pcs' ? (rs[0].host_name ?? `asset #${k}`) : k.startsWith('p:') ? 'a person (name hidden)' : k,
    sub: view === 'pcs' ? rs[0].department : view === 'people' ? Array.from(new Set(rs.map((r) => r.host_name).filter(Boolean))).join(', ') : null,
    tools: Array.from(new Set(rs.map((r) => r.name))), uses: rs.length, where: WHERE.filter((w) => rs.some((r) => r.where === w)),
    last_seen: rs.map((r) => r.last_seen ?? '').sort().pop() || null, risk: worst(rs.map((r) => r.risk)),
  })).sort((a, b) => RISK_ORDER.indexOf(a.risk) - RISK_ORDER.indexOf(b.risk) || b.tools.length - a.tools.length);
}

export default function ShadowAiPage() {
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission('assets:asset_inventory:edit');
  const [range, setRange] = useUrlState<string>('days', '30', RANGES.map((r) => r.value), 'replace');
  const [where, setWhere] = useUrlState<Where | 'all'>('where', 'all', ['all', ...WHERE], 'replace');
  const [view, setView] = useUrlState<View>('view', 'tools', VIEWS.map((v) => v.value));
  const [status, setStatus] = useUrlState<StatusF>('status', 'all', STATUS.map((s) => s.value), 'replace');
  // "tool:<key>" | "name:<catalogue name>" (from a finding) | "people:<user>" | "pcs:<id>" | "departments:<name>"
  const [focus, setFocus] = useUrlState<string>('focus', '');
  const [q, setQ] = useUrlState<string>('q', '', undefined, 'replace');
  const [decide, setDecide] = useState<{ target: AiApprovalTarget; initial: AiApprovalStatus } | null>(null);
  // a website or extension row: block it in the browsers of that row's PC (the shared software-enforcement dialog)
  const [block, setBlock] = useState<Omit<SoftwareEnforceDialogProps, 'onClose'> | null>(null);
  const openBlock = (r: ShadowRow, t: string) => setBlock({
    targetType: r.where === 'browser_ext' ? 'browser_extension' : 'web_domain', targetKey: t,
    // an AI catalogue tool: the block also sets its AI approval (one status); other sites keep the software decision only
    aiToolKey: sq.data?.tools.find((x) => x.key === r.key)?.catalogue_name ? r.key : undefined,
    target: { name: r.where === 'browser_ext' ? `${r.name} (${t})` : t, asset: { id: r.host_id as number, name: r.host_name ?? `PC ${r.host_id}` } },
  });
  const days = Number(range);
  const sq = useQuery({ queryKey: shadowKey(days), queryFn: () => getShadow(days), staleTime: 60_000, refetchInterval: 120_000,
    retry: (n, e) => statusOf(e) !== 403 && n < 2 });
  const d = sq.data;

  const at = focus.indexOf(':');
  const [fk, fv] = at > 0 ? [focus.slice(0, at), focus.slice(at + 1)] : ['', ''];
  const focusTool = useMemo(() => fk === 'tool' ? d?.tools.find((t) => t.key === fv)
    : fk === 'name' ? d?.tools.find((t) => [t.catalogue_name, t.name].some((n) => n?.toLowerCase() === fv.toLowerCase())) : undefined, [d, fk, fv]);
  const rows = useMemo(() => {
    if (!d) return [];
    const needle = q.trim().toLowerCase();
    return d.rows.filter((r) => (where === 'all' || r.where === where) && (status === 'all' || r.status === status)
      && (!fk || (fk === 'tool' || fk === 'name' ? r.key === focusTool?.key : fk === 'people' ? r.user === fv : fk === 'pcs' ? String(r.host_id) === fv : r.department === fv))
      && (!needle || [r.name, r.user, r.host_name, r.department, ...r.via].some((x) => x?.toLowerCase().includes(needle))));
  }, [d, where, status, fk, fv, focusTool, q]);
  const groups = useMemo(() => (view === 'tools' || view === 'uses' ? [] : groupBy(rows, view)), [rows, view]);
  const tools = useMemo(() => {
    const keys = new Set(rows.map((r) => r.key));
    return (d?.tools ?? []).filter((t) => keys.has(t.key));
  }, [d, rows]);

  const open = (key: string, name: string, s: AiApprovalStatus) => setDecide({ initial: s, target: {
    key, name, status: 'unreviewed',
    hosts: Array.from(new Map((d?.rows ?? []).filter((r) => r.key === key && r.host_id)
      .map((r) => [r.host_id as number, { host_asset_id: r.host_id as number, host_name: r.host_name }])).values()),
  } });
  const drill = (v: View, id: string) => { setFocus(`${v === 'tools' ? 'tool' : v}:${id}`); setView('uses'); };
  const saveList = async () => {
    const url = URL.createObjectURL(await downloadBlockList());
    Object.assign(document.createElement('a'), { href: url, download: 'rejected-ai-domains.csv' }).click();
    URL.revokeObjectURL(url);
  };

  const header = (
    <PageHeader title="Shadow AI" icon={EyeOff} className="!mb-2"
      breadcrumbs={[{ label: 'AI Governance', href: '/ai/overview' }, { label: 'Shadow AI', href: '/ai/shadow' },
        ...(focusTool ? [{ label: focusTool.name, href: `/ai/shadow?view=uses&focus=tool:${encodeURIComponent(focusTool.key)}` }] : [])]}
      subtitle="AI used without IT's approval: tools nobody reviewed yet, and rejected tools people still use."
      actions={(<>
        <Segmented label="Time range" value={range} options={RANGES} onChange={(v) => setRange(v)} />
        {d && <span className="hidden text-[11px] text-[#94A3B8] lg:inline">as of {fmtWhen(d.generated_at)}</span>}
        <button type="button" onClick={() => qc.invalidateQueries({ queryKey: ['ai-inventory', 'shadow'] })} className={BTN} aria-label="Refresh">
          <RefreshCw className={`h-3.5 w-3.5 ${sq.isFetching ? 'animate-spin' : ''}`} aria-hidden />Refresh</button>
      </>)} />
  );
  if (sq.isLoading) return <div className="flex min-h-0 flex-col">{header}<div className="h-[300px] animate-pulse rounded-[13px] bg-[#EEF1F5]" aria-busy="true" /></div>;
  if (sq.isError || !d) {
    const forbidden = statusOf(sq.error) === 403;
    return (
      <div className="flex min-h-0 flex-col">{header}
        <div role="alert" className="flex items-center gap-2 rounded-[11px] border border-[#F3C7C7] bg-[#FFF7F7] px-3 py-3 text-[12.5px] text-[#B23A3A]">
          <AlertTriangle className="h-4 w-4" aria-hidden />
          {forbidden ? 'You need the AI governance view permission to see Shadow AI.' : 'Shadow AI could not be loaded.'}
          {!forbidden && <button type="button" onClick={() => sq.refetch()} className={BTN}>Try again</button>}
        </div>
      </div>
    );
  }

  const c = d.counts;
  const focusLabel = focusTool ? `tool: ${focusTool.name}` : focus ? focus.replace(/^name:/, 'tool: ').replace(/^people:p:.*/, 'person: (name hidden)').replace(/^people:/, 'person: ')
    .replace(/^pcs:(\d+)/, (_, id) => `PC: ${d.rows.find((r) => String(r.host_id) === id)?.host_name ?? id}`).replace(/^departments:/, 'department: ') : '';
  return (
    <div className="flex min-h-0 flex-col" data-shadow-ai>
      {header}
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-2">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
            <Kpi n={c.tools} label="Unapproved AI tools" icon={Sparkles} tip="AI tools in use that IT has not approved" onClick={() => { setStatus('all'); setView('tools'); }} />
            <Kpi n={c.rule_broken} label="Rejected, still used" icon={ShieldAlert} tone={c.rule_broken ? '#B23A3A' : undefined}
              tip="Tools IT rejected that were seen again after the rejection" onClick={() => { setStatus('rule_broken'); setView('uses'); }} />
            <Kpi n={c.new_this_week} label="New this week" icon={Flame} tip="Tools first seen in the last 7 days" onClick={() => setView('tools')} />
            <Kpi n={c.high_risk} label="High-risk tools" icon={AlertTriangle} tone={c.high_risk ? '#A4511F' : undefined}
              tip="Rejected and still used, a high-risk AI service, or used in a sensitive department" onClick={() => setView('tools')} />
            <Kpi n={c.people} label="People" icon={Users} tip="People seen using unapproved AI" onClick={() => setView('people')} />
            <Kpi n={c.pcs} label="PCs" icon={Monitor} tip="PCs with unapproved AI" onClick={() => setView('pcs')} />
          </div>

          <Panel title="Where it was seen" sub="Click one to show only it. Browser websites keep the site, the day and how much it was used: no page title or chat text (full addresses only if an admin turned that on).">
            <div className="flex flex-col gap-2 px-3 pb-3">
              <WhereFilter value={where} counts={c.by_where} onChange={setWhere} />
              <TrendBars days={d.trend} only={where} />
              <p className="m-0 text-[11px] text-[#64748B]">Uses seen per day, from the PCs&apos; network watch and the network connectors (they report day by day). Installed apps, extensions and keys are counted above, not per day.</p>
            </div>
          </Panel>

          <Panel title="Unapproved AI" sub={`${rows.length.toLocaleString()} uses in the last ${days} days${d.truncated ? ' (first 5,000 shown)' : ''}`}
            right={<span className="flex flex-wrap items-center gap-2">
              <Segmented label="Status" value={status} options={STATUS} onChange={setStatus} />
              <Segmented label="Group by" value={view} options={VIEWS} onChange={(v) => { setView(v); if (v !== 'uses') setFocus(null); }} />
            </span>}>
            <div className="flex flex-col gap-2 px-3 pb-3">
              <div className="flex flex-wrap items-center gap-2">
                <label className="relative">
                  <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#94A3B8]" aria-hidden />
                  <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search tool, person, PC, department"
                    aria-label="Search" className="w-[280px] rounded-md border border-[#D5DBE3] py-1 pl-7 pr-2 text-[12.5px]" />
                </label>
                {focus && <button type="button" onClick={() => setFocus(null)} className={BTN}>{focusLabel}<X className="h-3 w-3" aria-hidden /></button>}
                <span className="flex-1" />
                {hasPermission('assets:ai_governance:view') && <button type="button" onClick={saveList} className={BTN}
                  title="The web addresses of every rejected AI tool, for the bank's proxy or firewall">Download block list</button>}
              </div>
              <div className="overflow-x-auto">
                {!rows.length ? (
                  <p className="m-0 py-8 text-center text-[12.5px] text-[#64748B]" data-shadow-empty>
                    {d.rows.length ? (fk === 'name' && !focusTool ? `${fv} is not unapproved AI in the last ${days} days (approved, or not seen).` : 'Nothing matches these filters.')
                      : <>No unapproved AI seen in the last {days} days. To see more, connect more: the <Link href="/agents" className={LINK}>CAIVA agent</Link> or
                        agentless scans on PCs (apps, browser extensions, AI keys and the <Link href="/ai/observability?tab=network" className={LINK}>network watch</Link>),
                        and a web proxy, NetFlow or your sign-in provider under <Link href="/asset-discovery?tab=connections" className={LINK}>connectors</Link>.</>}
                  </p>
                ) : view === 'tools' ? (
                  <ToolsTable tools={tools} canEdit={canEdit} onDecide={(t, s) => open(t.key, t.name, s)} onOpen={(k) => drill('tools', k)} />
                ) : view === 'uses' ? (
                  <UsesTable rows={rows} tools={d.tools} canEdit={canEdit} onDecide={(r, s) => open(r.key, r.name, s)} onBlock={openBlock} />
                ) : groups.length ? (
                  <GroupTable head={view === 'people' ? 'Person' : view === 'pcs' ? 'PC' : 'Department'} groups={groups} onOpen={(id) => drill(view, id)} />
                ) : (
                  <p className="m-0 py-8 text-center text-[12.5px] text-[#64748B]" data-shadow-empty>
                    {view === 'departments'
                      ? <>None of these PCs has a department yet. Set the Department of the PCs in the <Link href="/assets?tab=inventory" className={LINK}>asset inventory</Link> to see unapproved AI per department.</>
                      : 'None of these uses names a person (apps, keys and network sightings often carry none). See them By PC or Every use.'}
                  </p>
                )}
              </div>
            </div>
          </Panel>

          {d.setup && <ShadowSources setup={d.setup} />}
          <SensitiveDepartments current={d.sensitive_departments} />
        </div>
      </OneWindow>
      {decide && <AiApprovalDialog target={decide.target} initial={decide.initial} onClose={() => setDecide(null)} />}
      {block && <SoftwareEnforceDialog {...block} onClose={() => { setBlock(null); qc.invalidateQueries({ queryKey: ['ai-inventory'] }); }} />}
    </div>
  );
}
