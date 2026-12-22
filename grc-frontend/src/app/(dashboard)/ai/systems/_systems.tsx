'use client';

/** Systems tab: the AI systems and in-house models the organization runs (a credit scoring model, a fraud model, a chatbot
 *  on a vendor's API), entered by hand. Each has an owner, purpose, model / vendor, the data it uses and a lifecycle
 *  stage, and links to what CAIVA already knows: AI tools discovery found (IT Asset Inventory › AI register), gateway
 *  routes (kept apart by whose account they run on) and the AI criticality assessment. */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Empty, Failed, Loading, TD, TH, btn, compact, errText, input, label, primary, usd } from '@/components/ai/ui';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { confirmDialog } from '../../helpdesk/_confirm';
import {
  QK, critHref, deleteSystem, vendorHref, gatewayRequestsHref, getSystemUsage, getSystems, getUseCases, hostAiHref, hostShadowHref, hostUsageHref, linkUseCase, routeHref, saveSystem, toolHref,
  type AiSystem, type Meta, type Stage, type SystemBody, type UseCase,
} from './_api';
import { FilterBar, FilterSelect, LINK, Muted, PAGE, Pager, PickList, ScoreChip, StageChip, levelOf, matches } from './_ui';

const EMPTY: SystemBody = {
  name: '', kind: 'in_house', stage: 'planned', purpose: null, owner_user_id: null, model: null, vendor: null, data_classes: [],
  data_notes: null, ai_item_keys: [], gateway_route_ids: [], host_ids: [], criticality_item_id: null, notes: null,
};
const bodyOf = (s: AiSystem): SystemBody => ({
  name: s.name, kind: s.kind, stage: s.stage, purpose: s.purpose, owner_user_id: s.owner_user_id, model: s.model, vendor: s.vendor,
  data_classes: s.data_classes, data_notes: s.data_notes, ai_item_keys: s.ai_items.map((t) => t.key),
  gateway_route_ids: s.gateway_routes.map((r) => r.id), host_ids: s.hosts.map((h) => h.id), criticality_item_id: s.criticality?.id ?? null, notes: s.notes,
});
const level = (l: string | null) => (l ? l.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : 'Not scored yet');

/** Machines to pick: every PC or server discovery found AI on, plus any already linked that no longer has AI. */
function hostOptions(meta: Meta, editing: AiSystem | null) {
  const known = new Set(meta.hosts.map((h) => h.id));
  const gone = (editing?.hosts ?? []).filter((h) => !known.has(h.id));
  return [...meta.hosts, ...gone].map((h) => ({
    value: h.id,
    label: <>{h.name}{h.ip && h.ip !== h.name ? <span style={{ color: T.muted }}> · {h.ip}</span> : null}
      <span style={{ color: T.muted }}> · {h.tools.length ? h.tools.map((t) => t.name).join(', ') : 'no AI found now'}
        {h.users.length ? ` · used by ${h.users.slice(0, 3).join(', ')}${h.users.length > 3 ? ` +${h.users.length - 3}` : ''}` : ''}</span></>,
  }));
}

/** What the gateway saw of this system over 30 days, from its linked routes only. Totals only: no prompt or reply. */
function SystemUsagePanel({ id, linked }: { id: number; linked: number }) {
  const q = useQuery({ queryKey: ['ai-systems', 'usage', id], queryFn: () => getSystemUsage(id), enabled: linked > 0 });
  const box = 'rounded-md border px-3 py-2 text-[12px]';
  if (!linked) return <p className={`${box} m-0`} style={{ borderColor: T.border, color: T.muted }} data-system-usage>Link a gateway route to see this system's AI calls, blocked calls and cost here.</p>;
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  if (!q.data) return <Loading what="this system's gateway usage" />;
  const t = q.data.total;
  const stat = (n: string, v: string) => <div><div className="text-[15px] font-semibold tabular-nums" style={{ color: T.text }}>{v}</div><div style={{ color: T.muted }}>{n}</div></div>;
  return (
    <section className={box} style={{ borderColor: T.border }} data-system-usage aria-label="Gateway usage, last 30 days">
      <h3 className="m-0 mb-2 text-[12px] font-semibold" style={{ color: T.text }}>Gateway usage · last {q.data.days} days</h3>
      {!t || !t.requests ? <p className="m-0" style={{ color: T.muted }}>No calls through its routes in this period.</p> : (
        <>
          <div className="mb-2 grid grid-cols-2 gap-2 sm:grid-cols-5">
            {stat('calls', compact(t.requests))}{stat('blocked', compact(t.blocked))}{stat('personal data hidden', compact(t.masked))}
            {stat('failed', compact(t.errors))}{stat('cost', usd(t.cost_usd))}
          </div>
          <table className={`w-full border-collapse ${DENSE}`}>
            <thead><tr><th className={TH}>Route</th><th className={TH}>Calls</th><th className={TH}>Blocked</th><th className={TH}>Hidden</th><th className={TH}>Cost</th></tr></thead>
            <tbody>{q.data.routes.map((r) => (
              <tr key={r.id} className="border-b border-[#EEF1F4] last:border-0"><td className={TD}><Link href={routeHref(r)} className={LINK} style={{ color: T.base }}>{r.name}</Link> <span style={{ color: T.muted }}>· {r.model}</span></td>
                <td className={`${TD} tabular-nums`}>{compact(r.requests)}</td><td className={`${TD} tabular-nums`}>{compact(r.blocked)}</td>
                <td className={`${TD} tabular-nums`}>{compact(r.masked)}</td><td className={`${TD} tabular-nums`}>{usd(r.cost_usd)}</td></tr>
            ))}</tbody>
          </table>
          <p className="m-0 mt-2" style={{ color: T.muted }}>
            {q.data.keys.length ? <>Top keys: {q.data.keys.map((k) => `${k.name} (${compact(k.requests)})`).join(', ')}. </> : null}
            {q.data.machines.length ? <>Top machines: {q.data.machines.map((m, i) => <span key={`${m.id}-${m.label}`}>{i ? ', ' : ''}{m.id != null
              ? <Link href={hostAiHref(m.id)} className={LINK} style={{ color: T.base }}>{m.label}</Link> : m.label} ({compact(m.requests)})</span>)}.</> : null}
            {' '}<Link href={gatewayRequestsHref} className={LINK} style={{ color: T.base }}>Open the AI gateway request log</Link>
          </p>
        </>
      )}
    </section>
  );
}

/** A new system filled from an approved Help Desk use case: name, purpose, owner (matched by name), data and AI tools. */
function fromUseCaseBody(meta: Meta, u: UseCase): SystemBody {
  const owner = u.owner ? meta.users.find((x) => x.name.toLowerCase() === u.owner!.toLowerCase()) : undefined;
  const tools = new Set(meta.ai_tools.map((t) => t.key));
  return {
    ...EMPTY, name: u.subject, purpose: u.purpose, owner_user_id: owner?.id ?? null,
    data_classes: u.data_classes.filter((c) => meta.data_classes.includes(c)),
    ai_item_keys: u.ai_tools.map((t) => t.key).filter((k) => tools.has(k)),
    notes: `From Help Desk use case #${u.ticket_id}${u.affected ? `. Affects: ${u.affected}` : ''}`,
  };
}

function SystemForm({ meta, editing, canManage, onDone, fromUseCase }: {
  meta: Meta; editing: AiSystem | null; canManage: boolean; onDone: () => void; fromUseCase?: UseCase | null;
}) {
  const qc = useQueryClient();
  const [f, setF] = useState<SystemBody>(editing ? bodyOf(editing) : fromUseCase ? fromUseCaseBody(meta, fromUseCase) : EMPTY);
  const set = <K extends keyof SystemBody>(k: K, v: SystemBody[K]) => setF((x) => ({ ...x, [k]: v }));
  const txt = (v: string) => (v.trim() ? v : null);
  const save = useMutation({
    mutationFn: saveSystem,
    onSuccess: async (saved) => {
      // made from a use case: link that Help Desk ticket to the new system
      if (fromUseCase && !editing) await linkUseCase({ ticketId: fromUseCase.ticket_id, systemId: saved.id });
      qc.invalidateQueries({ queryKey: ['ai-systems'] }); onDone();
    },
  });
  const del = useMutation({
    mutationFn: deleteSystem,
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['ai-systems'] }); onDone(); },
  });
  const askDelete = async () => {
    if (editing && await confirmDialog({ title: 'Delete AI system', danger: true, confirmLabel: 'Delete',
      message: `Delete "${editing.name}"? Its use cases are unlinked (the Help Desk tickets stay) and its risks stay in the register without this link. This cannot be undone.` }))
      del.mutate(editing.id);
  };
  const ro = !canManage;
  const field = `${input} ${focusRing}`;
  const routes = (side: 'caiva' | 'own') => meta.gateway_routes.filter((r) => r.side === side)
    .map((r) => ({ value: r.id, label: <>{r.name} <span style={{ color: T.muted }}>· {r.model}</span></> }));
  const crit = meta.criticality.find((c) => c.id === f.criticality_item_id);
  return (
    <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); save.mutate({ id: editing?.id ?? null, body: f }); }} data-ai-system-form>
      {(save.isError || del.isError) && <Failed message={errText(save.error ?? del.error, save.isError ? 'save' : 'delete')} />}
      <label className={label} style={{ color: T.text }}>Name
        <input className={field} style={{ borderColor: T.border }} required maxLength={200} value={f.name} disabled={ro}
          onChange={(e) => set('name', e.target.value)} placeholder="e.g. Retail credit scoring model" />
      </label>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <label className={label} style={{ color: T.text }}>Built in-house or from a vendor
          <select className={field} style={{ borderColor: T.border }} value={f.kind} disabled={ro} onChange={(e) => set('kind', e.target.value as SystemBody['kind'])}>
            {meta.kinds.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
          </select>
        </label>
        <label className={label} style={{ color: T.text }}>Lifecycle stage
          <select className={field} style={{ borderColor: T.border }} value={f.stage} disabled={ro} onChange={(e) => set('stage', e.target.value as Stage)}>
            {meta.stages.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </label>
        <label className={label} style={{ color: T.text }}>Owner
          <select className={field} style={{ borderColor: T.border }} value={f.owner_user_id ?? ''} disabled={ro}
            onChange={(e) => set('owner_user_id', e.target.value ? Number(e.target.value) : null)}>
            <option value="">No owner yet</option>
            {meta.users.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
          </select>
        </label>
      </div>
      <label className={label} style={{ color: T.text }}>Purpose
        <textarea className={field} style={{ borderColor: T.border }} rows={3} maxLength={4000} value={f.purpose ?? ''} disabled={ro}
          onChange={(e) => set('purpose', txt(e.target.value))} placeholder="What it decides or produces, and for whom." />
      </label>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className={label} style={{ color: T.text }}>Model
          <input className={field} style={{ borderColor: T.border }} maxLength={200} value={f.model ?? ''} disabled={ro}
            onChange={(e) => set('model', txt(e.target.value))} placeholder="e.g. gradient boosting v3, GPT-4o" />
        </label>
        <label className={label} style={{ color: T.text }}>Vendor
          <input className={field} style={{ borderColor: T.border }} maxLength={200} value={f.vendor ?? ''} disabled={ro}
            onChange={(e) => set('vendor', txt(e.target.value))} placeholder="Blank when built in-house" />
          {f.vendor && <Link href={vendorHref(f.vendor)} className={`text-[11.5px] ${LINK}`} style={{ color: T.base }}>See this vendor in AI Vendors</Link>}
        </label>
      </div>
      <PickList legend="Data it uses" options={meta.data_classes.map((c) => ({ value: c, label: c }))} value={f.data_classes}
        onChange={(v) => set('data_classes', v)} disabled={ro} />
      <label className={label} style={{ color: T.text }}>More about the data
        <input className={field} style={{ borderColor: T.border }} maxLength={4000} value={f.data_notes ?? ''} disabled={ro}
          onChange={(e) => set('data_notes', txt(e.target.value))} placeholder="e.g. 5 years of loan repayment history from the core banking system" />
      </label>
      <PickList legend="AI tools it uses that discovery found" value={f.ai_item_keys} onChange={(v) => set('ai_item_keys', v)} disabled={ro}
        empty="Discovery has not found any AI tools yet."
        options={meta.ai_tools.map((t) => ({ value: t.key, label: <>{t.name} <span style={{ color: T.muted }}>· on {t.hosts} PC{t.hosts === 1 ? '' : 's'} or servers</span></> }))} />
      <PickList legend="PCs and servers it runs on" value={f.host_ids} onChange={(v) => set('host_ids', v)} disabled={ro}
        empty="Discovery has not found AI on any PC or server yet."
        options={hostOptions(meta, editing)} />
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <PickList legend="Gateway routes on CAIVA's own model" options={routes('caiva')} value={f.gateway_route_ids}
          onChange={(v) => set('gateway_route_ids', v)} disabled={ro} empty="No routes on CAIVA's own model." />
        <PickList legend="Gateway routes on your own AI account" options={routes('own')} value={f.gateway_route_ids}
          onChange={(v) => set('gateway_route_ids', v)} disabled={ro} empty="No routes on your own AI accounts." />
      </div>
      {editing && editing.hosts.length > 0 && (
        <p className="m-0 text-[12px]" style={{ color: T.ink2 }} data-system-hosts>Runs on:{' '}
          {editing.hosts.map((h, i) => <span key={h.id}>{i ? ' · ' : ''}<Link href={hostAiHref(h.id)} className={LINK} style={{ color: T.base }}>{h.name}</Link>{' '}
            (<Link href={hostUsageHref(h.id)} className={LINK} style={{ color: T.base }} title="This machine's AI sessions in AI Observability">AI use</Link>,{' '}
            <Link href={hostShadowHref(h.id)} className={LINK} style={{ color: T.base }} title="Unapproved AI on this machine in Shadow AI">unapproved AI</Link>)</span>)}
        </p>)}
      {editing && <SystemUsagePanel id={editing.id} linked={editing.gateway_routes.length} />}
      <label className={label} style={{ color: T.text }}>Criticality assessment
        <select className={field} style={{ borderColor: T.border }} value={f.criticality_item_id ?? ''} disabled={ro}
          onChange={(e) => set('criticality_item_id', e.target.value ? Number(e.target.value) : null)}>
          <option value="">None linked</option>
          {meta.criticality.map((c) => <option key={c.id} value={c.id}>{c.name} · {level(c.level)}</option>)}
        </select>
        <span className="text-[11.5px] font-normal" style={{ color: T.muted }}>
          {crit ? <Link href={critHref(crit.id)} className={LINK} style={{ color: T.base }}>Open this assessment</Link>
            : <>Not assessed? <Link href="/assets/criticality-assessments?tab=ai-system" className={LINK} style={{ color: T.base }}>Start an AI criticality assessment</Link>, then link it here.</>}
        </span>
      </label>
      <label className={label} style={{ color: T.text }}>Notes
        <textarea className={field} style={{ borderColor: T.border }} rows={2} maxLength={4000} value={f.notes ?? ''} disabled={ro}
          onChange={(e) => set('notes', txt(e.target.value))} />
      </label>
      {canManage && (
        <div className="flex items-center gap-2 border-t pt-3" style={{ borderColor: T.border }}>
          <button type="submit" className={primary} style={{ background: T.base }} disabled={save.isPending}>{save.isPending ? 'Saving…' : editing ? 'Save changes' : 'Register system'}</button>
          <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={onDone}>Cancel</button>
          {editing && <button type="button" className={`${btn} ml-auto`} style={{ borderColor: '#FECACA', color: T.danger, background: '#fff' }} disabled={del.isPending} onClick={askDelete}>Delete</button>}
        </div>
      )}
    </form>
  );
}

function Links({ s }: { s: AiSystem }) {
  const parts = [
    ...s.ai_items.map((t) => <Link key={`t${t.key}`} href={toolHref(t)} onClick={(e) => e.stopPropagation()} className={LINK} style={{ color: T.base }}>{t.name}</Link>),
    ...s.gateway_routes.map((r) => <span key={`r${r.id}`} title={r.side === 'caiva' ? "Gateway route on CAIVA's own model" : 'Gateway route on your own AI account'}>route {r.name}</span>),
    ...(s.hosts.length ? [<span key="h" title={s.hosts.map((h) => h.name).join(', ')}>on {s.hosts.length} machine{s.hosts.length === 1 ? '' : 's'}</span>] : []),
  ];
  return parts.length ? <span className="flex flex-wrap gap-x-2">{parts}</span> : <Muted />;
}

export function SystemsTab({ meta }: { meta: Meta }) {
  const q = useQuery({ queryKey: QK.systems, queryFn: getSystems });
  const [panel, setPanel] = useState<{ s: AiSystem | null } | null>(null);
  const [fromUc, setFromUc] = useUrlState<string>('from_uc', '', undefined, 'replace');
  const ucs = useQuery({ queryKey: QK.useCases, queryFn: getUseCases, enabled: !!fromUc });
  const fromUseCase = fromUc ? (ucs.data?.use_cases ?? []).find((u) => String(u.ticket_id) === fromUc) ?? null : null;
  const [search, setSearch] = useUrlState<string>('q', '', undefined, 'replace');
  const [stage, setStage] = useState('');
  const [page, setPage] = useState(0);
  const rows = useMemo(() => (q.data?.systems ?? []).filter((s) => (!stage || s.stage === stage)
    && matches(search, s.name, s.purpose, s.model, s.vendor, s.owner)), [q.data, search, stage]);
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the AI systems" />;
  const canManage = q.data.can_manage;
  const all = q.data.systems;
  const add = canManage ? <button type="button" className={primary} style={{ background: T.base }} onClick={() => setPanel({ s: null })} data-action="new-system"><Plus size={14} aria-hidden /> Register a system</button> : undefined;
  const live = all.filter((s) => s.stage === 'live');
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-systems-tab>
      <Box title="AI systems" right={add}
        sub={`Systems and models you run or build, entered by hand. ${live.length} live, ${live.filter((s) => !s.owner_user_id).length} of them without an owner. The AI tools that scans find stay in IT Asset Inventory › AI register; link them here.`}>
        {!all.length ? (
          <Empty title="No AI systems registered yet." action={add}>
            Register each AI system or in-house model (for example a credit scoring or fraud model) with its owner, purpose, data and stage.
          </Empty>
        ) : (
          <>
            <FilterBar q={search} setQ={(v) => { setSearch(v); setPage(0); }} placeholder="Search name, purpose, model, owner" count={`${rows.length} of ${all.length}`}>
              <FilterSelect label="Lifecycle stage" value={stage} onChange={(v) => { setStage(v); setPage(0); }}
                options={[{ value: '', label: 'Every stage' }, ...meta.stages]} />
            </FilterBar>
            <div className="overflow-x-auto">
              <table className={`w-full min-w-[1080px] table-fixed border-collapse ${DENSE}`}>
                <colgroup><col style={{ width: '24%' }} /><col style={{ width: 90 }} /><col style={{ width: 140 }} /><col /><col /><col style={{ width: 110 }} /><col style={{ width: 80 }} /><col style={{ width: 120 }} /></colgroup>
                <thead><tr><th className={TH}>System</th><th className={TH}>Stage</th><th className={TH}>Owner</th><th className={TH}>Data it uses</th><th className={TH}>Linked</th><th className={TH}>Criticality</th><th className={TH}>Use cases</th><th className={TH}>Open risks</th></tr></thead>
                <tbody>
                  {rows.slice(page * PAGE, (page + 1) * PAGE).map((s) => (
                    <tr key={s.id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F6F7FB]" onClick={() => setPanel({ s })} data-ai-system={s.id}>
                      <td className={TD}>
                        <button type="button" className={`max-w-full truncate text-left ${LINK}`} style={{ color: T.base }} onClick={(e) => { e.stopPropagation(); setPanel({ s }); }}>{s.name}</button>
                        <span className="block truncate text-[11px]" style={{ color: T.muted }} title={s.purpose ?? undefined}>
                          {[s.kind === 'in_house' ? 'In-house' : s.vendor || 'Vendor', s.model].filter(Boolean).join(' · ')}
                        </span>
                      </td>
                      <td className={TD}><StageChip stage={s.stage} /></td>
                      <td className={`${TD} truncate`}>{s.owner ?? <span style={{ color: T.warning }}>No owner</span>}</td>
                      <td className={`${TD} truncate`} title={s.data_classes.join(', ')}>{s.data_classes.join(', ') || <Muted />}</td>
                      <td className={`${TD} truncate`}><Links s={s} /></td>
                      <td className={TD}>{s.criticality
                        ? <Link href={critHref(s.criticality.id)} onClick={(e) => e.stopPropagation()} className={LINK} style={{ color: T.base }}>{level(s.criticality.level)}</Link> : <Muted>Not linked</Muted>}</td>
                      <td className={`${TD} tabular-nums`}>{s.use_cases || <Muted>0</Muted>}</td>
                      <td className={TD}>{s.risks.open ? <span className="inline-flex items-center gap-1.5"><span className="tabular-nums">{s.risks.open}</span>
                        <ScoreChip score={s.risks.top_score} level={levelOf(s.risks.top_score)} /></span> : <Muted>0</Muted>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!rows.length && <p className="m-0 px-3 py-4 text-[12.5px]" style={{ color: T.muted }}>No system matches these filters.</p>}
            <Pager page={page} total={rows.length} setPage={setPage} />
          </>
        )}
      </Box>
      <RightSlidePanel isOpen={panel != null || (!!fromUseCase && canManage)} onClose={() => { setPanel(null); setFromUc(''); }} width="w-full max-w-2xl"
        title={panel?.s ? panel.s.name : fromUseCase && !panel ? `Register an AI system from use case #${fromUseCase.ticket_id}` : 'Register an AI system'} subtitle={panel?.s && !canManage ? 'You can view this system; changing it needs the AI governance manage permission.' : undefined}>
        {panel && <SystemForm key={panel.s?.id ?? 'new'} meta={meta} editing={panel.s} canManage={canManage} onDone={() => setPanel(null)} />}
        {!panel && fromUseCase && canManage && <SystemForm key={`uc-${fromUseCase.ticket_id}`} meta={meta} editing={null} canManage={canManage}
          fromUseCase={fromUseCase} onDone={() => setFromUc('')} />}
      </RightSlidePanel>
    </div>
  );
}
