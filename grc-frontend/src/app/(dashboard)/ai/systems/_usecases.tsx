'use client';

/** Use cases tab: the Help Desk "Register an AI use case" requests, read live from their tickets (purpose, business
 *  owner, data classes, who is affected, AI tools, known risks, the approval). Help Desk keeps the only form: "Add use
 *  case" opens it. Here a use case is linked to the AI system it belongs to. */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ExternalLink, Plus } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Empty, Failed, Field, Loading, TD, TH, dateOnly, errText, primary } from '@/components/ai/ui';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { QK, getUseCases, linkUseCase, ticketHref, toolHref, useCaseFormHref, type Meta, type UseCase, type UseCaseForm } from './_api';
import { DecisionChip, FilterBar, FilterSelect, LINK, Muted, PAGE, Pager, ScoreChip, levelOf, matches } from './_ui';

const DECISIONS = [{ value: '', label: 'Every decision' }, { value: 'approved', label: 'Approved' },
  { value: 'waiting', label: 'Waiting for approval' }, { value: 'rejected', label: 'Rejected' }];

function SystemPicker({ u, meta, canManage }: { u: UseCase; meta: Meta; canManage: boolean }) {
  const qc = useQueryClient();
  const m = useMutation({ mutationFn: linkUseCase, onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-systems'] }) });
  if (!canManage) return u.system ? <span className="truncate">{u.system.name}</span> : <Muted>Not linked</Muted>;
  return (
    <span className="flex min-w-0 flex-col">
      <select value={u.system?.id ?? ''} disabled={m.isPending} aria-label={`AI system of ${u.subject}`} onClick={(e) => e.stopPropagation()}
        onChange={(e) => m.mutate({ ticketId: u.ticket_id, systemId: e.target.value ? Number(e.target.value) : null })}
        className={`w-full rounded-md border bg-white px-1.5 py-0.5 text-[12px] ${focusRing}`} style={{ borderColor: T.border }}>
        <option value="">Not linked</option>
        {meta.systems.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
      </select>
      {!u.system && u.decision === 'approved' && (
        <Link href={`/ai/systems?tab=systems&from_uc=${u.ticket_id}`} onClick={(e) => e.stopPropagation()} className="mt-0.5 text-[11px] font-semibold hover:underline"
          style={{ color: T.base }} data-action="system-from-use-case">+ Create AI system from this</Link>)}
      {m.isError && <span role="alert" className="text-[11px]" style={{ color: T.danger }}>{errText(m.error)}</span>}
    </span>
  );
}

function AddButton({ form }: { form: UseCaseForm | null }) {
  if (!form) return <span className="text-[12px]" style={{ color: T.muted }}>The Help Desk use case form is not set up.</span>;
  return <Link href={useCaseFormHref(form)} className={`${primary} no-underline`} style={{ background: T.base }} data-action="add-use-case"><Plus size={14} aria-hidden /> Add use case</Link>;
}

function Detail({ u, meta, canManage }: { u: UseCase; meta: Meta; canManage: boolean }) {
  return (
    <div className="flex flex-col gap-4">
      <dl className="grid grid-cols-[150px_1fr] gap-x-3 gap-y-2">
        <Field k="Help Desk request"><Link href={ticketHref(u.ticket_id)} className={`${LINK} inline-flex items-center gap-1`} style={{ color: T.base }}>#{u.ticket_id} <ExternalLink size={12} aria-hidden /></Link></Field>
        <Field k="Decision"><DecisionChip decision={u.decision} /></Field>
        <Field k="Purpose">{u.purpose}</Field>
        <Field k="Business owner">{u.owner}</Field>
        <Field k="Data classes">{u.data_classes.join(', ') || null}</Field>
        <Field k="Who is affected">{u.affected}</Field>
        <Field k="AI tools">{u.ai_tools.length ? <span className="flex flex-wrap gap-x-2">{u.ai_tools.map((t) => <Link key={t.key} href={toolHref(t)} className={LINK} style={{ color: T.base }}>{t.name}</Link>)}</span> : null}</Field>
        <Field k="Known risks">{u.known_risks == null ? null : u.known_risks ? 'Yes' : 'No'}</Field>
        {u.risk_notes && <Field k="Risks and controls"><span className="whitespace-pre-wrap">{u.risk_notes}</span></Field>}
        <Field k="Requested">{u.requested_at ? `${dateOnly(u.requested_at)}${u.requested_by ? ` by ${u.requested_by}` : ''}` : null}</Field>
        <Field k="AI system"><SystemPicker u={u} meta={meta} canManage={canManage} /></Field>
        <Field k="Open risks">{u.risks.open ? `${u.risks.open} (see the Risks tab)` : 'None'}</Field>
      </dl>
      <p className="m-0 text-[12px]" style={{ color: T.muted }}>The answers come from the Help Desk request. Change them on the request itself.</p>
    </div>
  );
}

export function UseCasesTab({ meta }: { meta: Meta }) {
  const q = useQuery({ queryKey: QK.useCases, queryFn: getUseCases });
  const [open, setOpen] = useState<number | null>(null);
  const [search, setSearch] = useState('');
  const [decision, setDecision] = useState('');
  const [system, setSystem] = useState('');
  const [page, setPage] = useState(0);
  const rows = useMemo(() => (q.data?.use_cases ?? []).filter((u) => (!decision || u.decision === decision)
    && (!system || (system === 'none' ? !u.system : String(u.system?.id) === system))
    && matches(search, u.subject, u.purpose, u.owner, u.affected, ...u.ai_tools.map((t) => t.name))), [q.data, search, decision, system]);
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the AI use cases" />;
  const { use_cases: all, form, can_manage: canManage } = q.data;
  const current = all.find((u) => u.ticket_id === open) ?? null;
  const unlinked = all.filter((u) => u.decision === 'approved' && !u.system).length;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-usecases-tab>
      <Box title="AI use cases" right={<AddButton form={form} />}
        sub={`How teams use AI, registered through the Help Desk request "Register an AI use case" and approved there. ${unlinked ? `${unlinked} approved use case${unlinked === 1 ? ' is' : 's are'} not linked to an AI system yet.` : ''}`}>
        {!all.length ? (
          <Empty title="No AI use cases registered yet." action={<AddButton form={form} />}>
            Teams register how they use AI with the Help Desk request &ldquo;Register an AI use case&rdquo;. Each one appears here once it is submitted.
          </Empty>
        ) : (
          <>
            <FilterBar q={search} setQ={(v) => { setSearch(v); setPage(0); }} placeholder="Search use case, purpose, owner, tool" count={`${rows.length} of ${all.length}`}>
              <FilterSelect label="Decision" value={decision} onChange={(v) => { setDecision(v); setPage(0); }} options={DECISIONS} />
              <FilterSelect label="AI system" value={system} onChange={(v) => { setSystem(v); setPage(0); }}
                options={[{ value: '', label: 'Any AI system' }, { value: 'none', label: 'Not linked' }, ...meta.systems.map((s) => ({ value: String(s.id), label: s.name }))]} />
            </FilterBar>
            <div className="overflow-x-auto">
              <table className={`w-full min-w-[1180px] table-fixed border-collapse ${DENSE}`}>
                <colgroup><col style={{ width: '20%' }} /><col style={{ width: 150 }} /><col /><col style={{ width: 130 }} /><col style={{ width: 150 }} /><col style={{ width: 120 }} /><col style={{ width: 140 }} /><col style={{ width: 170 }} /><col style={{ width: 96 }} /></colgroup>
                <thead><tr><th className={TH}>Use case</th><th className={TH}>Decision</th><th className={TH}>Purpose</th><th className={TH}>Business owner</th><th className={TH}>Data classes</th><th className={TH}>Who is affected</th><th className={TH}>AI tools</th><th className={TH}>AI system</th><th className={TH}>Open risks</th></tr></thead>
                <tbody>
                  {rows.slice(page * PAGE, (page + 1) * PAGE).map((u) => (
                    <tr key={u.ticket_id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F6F7FB]" onClick={() => setOpen(u.ticket_id)} data-use-case={u.ticket_id}>
                      <td className={TD}>
                        <button type="button" className={`max-w-full truncate text-left ${LINK}`} style={{ color: T.base }} onClick={(e) => { e.stopPropagation(); setOpen(u.ticket_id); }}>{u.subject}</button>
                        <span className="block truncate text-[11px]" style={{ color: T.muted }}>#{u.ticket_id}{u.requested_at ? ` · ${dateOnly(u.requested_at)}` : ''}</span>
                      </td>
                      <td className={TD}><DecisionChip decision={u.decision} /></td>
                      <td className={`${TD} truncate`} title={u.purpose ?? undefined}>{u.purpose ?? <Muted />}</td>
                      <td className={`${TD} truncate`}>{u.owner ?? <Muted />}</td>
                      <td className={`${TD} truncate`} title={u.data_classes.join(', ')}>{u.data_classes.join(', ') || <Muted />}</td>
                      <td className={`${TD} truncate`}>{u.affected ?? <Muted />}</td>
                      <td className={`${TD} truncate`} title={u.ai_tools.map((t) => t.name).join(', ')}>{u.ai_tools.map((t) => t.name).join(', ') || <Muted />}</td>
                      <td className={TD}><SystemPicker u={u} meta={meta} canManage={canManage} /></td>
                      <td className={TD}>{u.risks.open ? <span className="inline-flex items-center gap-1.5"><span className="tabular-nums">{u.risks.open}</span><ScoreChip score={u.risks.top_score} level={levelOf(u.risks.top_score)} /></span> : <Muted>0</Muted>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!rows.length && <p className="m-0 px-3 py-4 text-[12.5px]" style={{ color: T.muted }}>No use case matches these filters.</p>}
            <Pager page={page} total={rows.length} setPage={setPage} />
          </>
        )}
      </Box>
      <RightSlidePanel isOpen={current != null} onClose={() => setOpen(null)} width="w-full max-w-xl" title={current?.subject ?? 'AI use case'} subtitle="AI use case from the Help Desk">
        {current && <Detail u={current} meta={meta} canManage={canManage} />}
      </RightSlidePanel>
    </div>
  );
}
