'use client';

/** Risks tab: the AI risk register. Each risk sits against an AI system or a use case, with likelihood × impact (1–25),
 *  an owner, a mitigation, a review date and a status. Risks are kept in the organization's risk register (grc_risks),
 *  so AI risks bridged from the uploaded AI risk assessment template appear here too. Open AI findings (scans, the AI
 *  register) are offered as suggested risks: one per kind of finding, however many PCs have it. */
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Lightbulb, Plus } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { SEV, T, focusRing } from '@/lib/interactive/tokens';
import { Empty, Failed, Loading, TD, TH, btn, dateOnly, errText, input, label, primary } from '@/components/ai/ui';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { confirmDialog } from '../../helpdesk/_confirm';
import {
  QK, deleteRisk, getRisks, getSuggested, getUseCases, saveRisk, type AiRisk, type Meta, type RiskBody, type RiskStatus, type Suggestion,
} from './_api';
import { FilterBar, FilterSelect, LINK, Muted, PAGE, Pager, RiskStatusChip, ScoreChip, levelOf, matches } from './_ui';

const LIKELIHOOD = ['Rare', 'Unlikely', 'Possible', 'Likely', 'Almost certain'];
const IMPACT = ['Minor', 'Moderate', 'Significant', 'Major', 'Severe'];
const SUGGESTIONS_SHOWN = 5;

type Draft = { id: number | null; body: RiskBody; from?: Suggestion };
const blank = (meta: Meta, over: Partial<RiskBody> = {}): RiskBody => ({
  title: '', description: null, category: meta.risk_categories[0], likelihood: 3, impact: 3, owner_user_id: null, mitigation: null,
  review_date: null, status: 'open', system_id: null, use_case_ticket_id: null, ...over,
});
const bodyOf = (r: AiRisk, meta: Meta): RiskBody => ({
  title: r.title, description: r.description, category: r.category && meta.risk_categories.includes(r.category) ? r.category : meta.risk_categories[0],
  likelihood: r.likelihood ?? 3, impact: r.impact ?? 3, owner_user_id: r.owner_user_id, mitigation: r.mitigation, review_date: r.review_date,
  status: r.status, system_id: r.system?.id ?? null, use_case_ticket_id: r.use_case?.ticket_id ?? null,
});
const fromSuggestion = (s: Suggestion, meta: Meta): Draft => ({
  id: null, from: s, body: blank(meta, {
    title: s.title, likelihood: s.likelihood, impact: s.impact, mitigation: s.mitigation, finding_key: s.finding_key,
    category: /exposed|mcp|key|secret|public/i.test(s.title) ? 'Security and misuse' : /unapproved|rejected/i.test(s.title) ? 'Third party or vendor' : meta.risk_categories[0],
    description: `${s.findings} open AI finding${s.findings === 1 ? '' : 's'} on ${s.host_count} host${s.host_count === 1 ? '' : 's'} (${s.hosts.join(', ')}${s.host_count > s.hosts.length ? ' and more' : ''}).${s.description ? `\n\n${s.description}` : ''}`,
  }),
});

function RiskForm({ meta, draft, canManage, onDone }: { meta: Meta; draft: Draft; canManage: boolean; onDone: () => void }) {
  const qc = useQueryClient();
  const ucs = useQuery({ queryKey: QK.useCases, queryFn: getUseCases });
  const [f, setF] = useState<RiskBody>(draft.body);
  const set = <K extends keyof RiskBody>(k: K, v: RiskBody[K]) => setF((x) => ({ ...x, [k]: v }));
  const txt = (v: string) => (v.trim() ? v : null);
  const done = () => { qc.invalidateQueries({ queryKey: ['ai-systems'] }); onDone(); };
  const save = useMutation({ mutationFn: saveRisk, onSuccess: done });
  const del = useMutation({ mutationFn: deleteRisk, onSuccess: done });
  const askDelete = async () => {
    if (draft.id != null && await confirmDialog({ title: 'Delete risk', danger: true, confirmLabel: 'Delete',
      message: `Delete "${f.title}" from the risk register? This cannot be undone. To keep its history, set its status to Closed instead.` }))
      del.mutate(draft.id);
  };
  const ro = !canManage;
  const field = `${input} ${focusRing}`;
  const score = f.likelihood * f.impact;
  const lv = levelOf(score);
  return (
    <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); save.mutate({ id: draft.id, body: f }); }} data-ai-risk-form>
      {(save.isError || del.isError) && <Failed message={errText(save.error ?? del.error, save.isError ? 'save' : 'delete')} />}
      {draft.from && (
        <p className="m-0 rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: '#BFDBFE', background: '#EFF6FF', color: '#1E3A8A' }}>
          Filled in from {draft.from.findings} open AI finding{draft.from.findings === 1 ? '' : 's'}. Check it, link the AI system or use case it affects, and save.
        </p>
      )}
      <label className={label} style={{ color: T.text }}>Risk
        <input className={field} style={{ borderColor: T.border }} required maxLength={255} value={f.title} disabled={ro} onChange={(e) => set('title', e.target.value)}
          placeholder="e.g. Chatbot gives customers wrong fee information" />
      </label>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className={label} style={{ color: T.text }}>Category
          <select className={field} style={{ borderColor: T.border }} value={f.category} disabled={ro} onChange={(e) => set('category', e.target.value)}>
            {meta.risk_categories.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <label className={label} style={{ color: T.text }}>Status
          <select className={field} style={{ borderColor: T.border }} value={f.status} disabled={ro} onChange={(e) => set('status', e.target.value as RiskStatus)}>
            {meta.risk_statuses.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
        </label>
      </div>
      <label className={label} style={{ color: T.text }}>What could happen
        <textarea className={field} style={{ borderColor: T.border }} rows={3} maxLength={4000} value={f.description ?? ''} disabled={ro} onChange={(e) => set('description', txt(e.target.value))} />
      </label>
      <div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-[1fr_1fr_auto]">
        <label className={label} style={{ color: T.text }}>Likelihood
          <select className={field} style={{ borderColor: T.border }} value={f.likelihood} disabled={ro} onChange={(e) => set('likelihood', Number(e.target.value))}>
            {LIKELIHOOD.map((l, i) => <option key={l} value={i + 1}>{i + 1} · {l}</option>)}
          </select>
        </label>
        <label className={label} style={{ color: T.text }}>Impact
          <select className={field} style={{ borderColor: T.border }} value={f.impact} disabled={ro} onChange={(e) => set('impact', Number(e.target.value))}>
            {IMPACT.map((l, i) => <option key={l} value={i + 1}>{i + 1} · {l}</option>)}
          </select>
        </label>
        <div className="flex flex-col gap-1 pb-1 text-[12px] font-semibold" style={{ color: T.text }}>Score<ScoreChip score={score} level={lv} /></div>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className={label} style={{ color: T.text }}>AI system
          <select className={field} style={{ borderColor: T.border }} value={f.system_id ?? ''} disabled={ro} onChange={(e) => set('system_id', e.target.value ? Number(e.target.value) : null)}>
            <option value="">None</option>
            {meta.systems.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </label>
        <label className={label} style={{ color: T.text }}>Use case
          <select className={field} style={{ borderColor: T.border }} value={f.use_case_ticket_id ?? ''} disabled={ro || !ucs.data} onChange={(e) => set('use_case_ticket_id', e.target.value ? Number(e.target.value) : null)}>
            <option value="">None</option>
            {(ucs.data?.use_cases ?? []).map((u) => <option key={u.ticket_id} value={u.ticket_id}>#{u.ticket_id} {u.subject}</option>)}
          </select>
        </label>
      </div>
      {!f.system_id && !f.use_case_ticket_id && <p className="m-0 text-[11.5px]" style={{ color: T.warning }}>Link the AI system or use case this risk is about, so it shows against it.</p>}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className={label} style={{ color: T.text }}>Owner
          <select className={field} style={{ borderColor: T.border }} value={f.owner_user_id ?? ''} disabled={ro} onChange={(e) => set('owner_user_id', e.target.value ? Number(e.target.value) : null)}>
            <option value="">No owner yet</option>
            {meta.users.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
          </select>
        </label>
        <label className={label} style={{ color: T.text }}>Review by
          <input type="date" className={field} style={{ borderColor: T.border }} value={f.review_date ?? ''} disabled={ro} onChange={(e) => set('review_date', e.target.value || null)} />
        </label>
      </div>
      <label className={label} style={{ color: T.text }}>Mitigation
        <textarea className={field} style={{ borderColor: T.border }} rows={3} maxLength={4000} value={f.mitigation ?? ''} disabled={ro} onChange={(e) => set('mitigation', txt(e.target.value))}
          placeholder="What reduces it: controls in place and actions planned." />
      </label>
      {canManage && (
        <div className="flex items-center gap-2 border-t pt-3" style={{ borderColor: T.border }}>
          <button type="submit" className={primary} style={{ background: T.base }} disabled={save.isPending}>{save.isPending ? 'Saving…' : draft.id == null ? 'Add to register' : 'Save changes'}</button>
          <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={onDone}>Cancel</button>
          {draft.id != null && <button type="button" className={`${btn} ml-auto`} style={{ borderColor: '#FECACA', color: T.danger, background: '#fff' }} disabled={del.isPending} onClick={askDelete}>Delete</button>}
        </div>
      )}
    </form>
  );
}

/** Open risks on a 5 × 5 grid (impact up, likelihood across); a cell filters the table to it. */
function HeatMap({ risks, cell, setCell }: { risks: AiRisk[]; cell: string; setCell: (c: string) => void }) {
  const n = (l: number, i: number) => risks.filter((r) => r.likelihood === l && r.impact === i).length;
  return (
    <div className="flex items-stretch gap-2" data-ai-risk-heatmap>
      <span className="text-[10.5px] font-semibold uppercase tracking-[.04em] [writing-mode:vertical-rl] rotate-180 text-center" style={{ color: T.muted }}>Impact</span>
      <div className="flex flex-col gap-1">
        <div className="grid grid-cols-5 gap-1">
          {[5, 4, 3, 2, 1].flatMap((i) => [1, 2, 3, 4, 5].map((l) => {
            const c = n(l, i);
            const s = SEV[levelOf(l * i) ?? 'low'];
            const key = `${l}x${i}`;
            return (
              <button key={key} type="button" onClick={() => setCell(cell === key ? '' : key)} aria-pressed={cell === key}
                aria-label={`Likelihood ${l} ${LIKELIHOOD[l - 1]}, impact ${i} ${IMPACT[i - 1]}: ${c} open risk${c === 1 ? '' : 's'}`}
                className={`h-7 w-9 rounded text-[11.5px] font-bold tabular-nums ${focusRing}`}
                style={{ background: c ? s.bg : T.subtle, color: c ? s.ink : T.faint, outline: cell === key ? `2px solid ${T.base}` : undefined }}>{c || ''}</button>
            );
          }))}
        </div>
        <span className="text-center text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>Likelihood</span>
      </div>
    </div>
  );
}

function Kpi({ n, label: l, tone }: { n: number; label: string; tone?: string }) {
  return (
    <span className="flex min-w-[120px] flex-col rounded-lg border px-3 py-2" style={{ borderColor: T.border }}>
      <span className="text-[20px] font-bold tabular-nums" style={{ color: n && tone ? tone : T.text }}>{n}</span>
      <span className="text-[11.5px]" style={{ color: T.muted }}>{l}</span>
    </span>
  );
}

function Suggested({ meta, canManage, onPick }: { meta: Meta; canManage: boolean; onPick: (d: Draft) => void }) {
  const q = useQuery({ queryKey: QK.suggested, queryFn: getSuggested });
  const [all, setAll] = useState(false);
  const items = q.data?.suggestions ?? [];
  if (q.isError) return <Failed message={errText(q.error, 'view the suggested risks for')} onRetry={() => q.refetch()} />;
  if (!items.length) return null;
  return (
    <Box title="Suggested from open AI findings" data-ai-risk-suggestions=""
      sub="Issues the scans found in AI tools that are still open. Each kind of finding is suggested once, however many PCs have it; likelihood grows with the number of hosts, impact follows the worst severity."
      right={<span className="inline-flex items-center gap-1 text-[12px]" style={{ color: T.muted }}><Lightbulb size={13} aria-hidden /> {items.length} suggestion{items.length === 1 ? '' : 's'}</span>}>
      <ul className="m-0 list-none divide-y p-0" style={{ borderColor: T.line }}>
        {(all ? items : items.slice(0, SUGGESTIONS_SHOWN)).map((s) => (
          <li key={s.finding_key} className="flex flex-wrap items-center gap-3 px-4 py-2 text-[12.5px]" data-suggestion={s.finding_key}>
            <ScoreChip score={s.score} level={s.level} />
            <span className="min-w-0 flex-1">
              <span className="font-semibold" style={{ color: T.text }}>{s.title}</span>
              <span className="block text-[11.5px]" style={{ color: T.muted }}>{s.findings} open finding{s.findings === 1 ? '' : 's'} on {s.host_count} host{s.host_count === 1 ? '' : 's'}: {s.hosts.slice(0, 4).join(', ')}{s.host_count > 4 ? ` and ${s.host_count - 4} more` : ''}</span>
            </span>
            {canManage && <button type="button" className={btn} style={{ borderColor: T.base, color: T.base, background: '#fff' }} onClick={() => onPick(fromSuggestion(s, meta))}>Register as risk</button>}
          </li>
        ))}
      </ul>
      {items.length > SUGGESTIONS_SHOWN && (
        <button type="button" className={`m-2 self-start border-0 bg-transparent px-2 text-[12px] ${LINK}`} style={{ color: T.base }} onClick={() => setAll(!all)}>
          {all ? 'Show fewer' : `Show all ${items.length}`}
        </button>
      )}
    </Box>
  );
}

const STATUS_FILTER = [{ value: 'active', label: 'Not closed' }, { value: '', label: 'Every status' }, { value: 'open', label: 'Open' },
  { value: 'mitigating', label: 'Being mitigated' }, { value: 'accepted', label: 'Accepted' }, { value: 'closed', label: 'Closed' }];

export function RisksTab({ meta }: { meta: Meta }) {
  const q = useQuery({ queryKey: QK.risks, queryFn: getRisks });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [search, setSearch] = useState('');
  const [status, setStatus] = useState('active');
  const [late, setLate] = useState(false);
  const [cell, setCell] = useState('');
  const [page, setPage] = useState(0);
  const all = q.data?.risks ?? [];
  const live = all.filter((r) => r.status !== 'closed');
  const rows = useMemo(() => all.filter((r) => (status === 'active' ? r.status !== 'closed' : !status || r.status === status)
    && (!late || r.overdue) && (!cell || `${r.likelihood}x${r.impact}` === cell)
    && matches(search, r.title, r.category, r.owner, r.system?.name, r.use_case?.subject, r.mitigation)), [all, status, late, cell, search]);
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the AI risks" />;
  const canManage = q.data.can_manage;
  const reset = () => setPage(0);
  const add = canManage ? <button type="button" className={primary} style={{ background: T.base }} onClick={() => setDraft({ id: null, body: blank(meta) })} data-action="new-risk"><Plus size={14} aria-hidden /> Add a risk</button> : undefined;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-risks-tab>
      <Suggested meta={meta} canManage={canManage} onPick={setDraft} />
      <Box title="AI risk register" right={add}
        sub="Risks of the AI systems and use cases above, scored likelihood × impact (1–25: low up to 4, medium 5–9, high 10–14, critical 15 and above). They are part of the organization's risk register.">
        {!all.length ? (
          <Empty title="No AI risks registered yet." action={add}>Add the risks of each AI system or use case, or register one of the suggestions from open AI findings.</Empty>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-4 border-b px-4 py-3" style={{ borderColor: T.border }}>
              <HeatMap risks={live} cell={cell} setCell={(c) => { setCell(c); reset(); }} />
              <div className="flex flex-wrap gap-2">
                <Kpi n={live.length} label="open risks" />
                <Kpi n={live.filter((r) => r.level === 'high' || r.level === 'critical').length} label="high or critical" tone={SEV.high.ink} />
                <button type="button" className={`rounded-lg text-left ${focusRing}`} onClick={() => { setLate(!late); reset(); }} aria-pressed={late} title="Show only these">
                  <Kpi n={live.filter((r) => r.overdue).length} label={late ? 'past review date (shown)' : 'past review date'} tone={T.danger} />
                </button>
                <Kpi n={live.filter((r) => !r.owner_user_id).length} label="without an owner" tone={T.warning} />
              </div>
            </div>
            <FilterBar q={search} setQ={(v) => { setSearch(v); reset(); }} placeholder="Search risk, owner, system, use case" count={`${rows.length} of ${all.length}`}>
              <FilterSelect label="Status" value={status} onChange={(v) => { setStatus(v); reset(); }} options={STATUS_FILTER} />
              <label className="inline-flex items-center gap-1.5 text-[12.5px]" style={{ color: T.ink2 }}>
                <input type="checkbox" className={focusRing} checked={late} onChange={(e) => { setLate(e.target.checked); reset(); }} /> Past review date
              </label>
              {cell && <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={() => setCell('')}>Likelihood {cell.split('x')[0]} × impact {cell.split('x')[1]} ✕</button>}
            </FilterBar>
            <div className="overflow-x-auto">
              <table className={`w-full min-w-[1100px] table-fixed border-collapse ${DENSE}`}>
                <colgroup><col style={{ width: '28%' }} /><col style={{ width: 120 }} /><col style={{ width: 120 }} /><col style={{ width: 140 }} /><col style={{ width: 110 }} /><col /><col style={{ width: 120 }} /></colgroup>
                <thead><tr><th className={TH}>Risk</th><th className={TH}>Score</th><th className={TH}>Status</th><th className={TH}>Owner</th><th className={TH}>Review by</th><th className={TH}>Against</th><th className={TH}>Source</th></tr></thead>
                <tbody>
                  {rows.slice(page * PAGE, (page + 1) * PAGE).map((r) => (
                    <tr key={r.id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F6F7FB]" onClick={() => setDraft({ id: r.id, body: bodyOf(r, meta) })} data-ai-risk={r.id}>
                      <td className={TD}>
                        <button type="button" className={`max-w-full truncate text-left ${LINK}`} style={{ color: T.base }} onClick={(e) => { e.stopPropagation(); setDraft({ id: r.id, body: bodyOf(r, meta) }); }} title={r.title}>{r.title}</button>
                        <span className="block truncate text-[11px]" style={{ color: T.muted }} title={r.mitigation ?? undefined}>{r.category ?? 'No category'}{r.mitigation ? ` · ${r.mitigation}` : ' · no mitigation yet'}</span>
                      </td>
                      <td className={TD}><ScoreChip score={r.score} level={r.level} /><span className="block text-[10.5px] tabular-nums" style={{ color: T.muted }}>{r.likelihood ?? '?'} × {r.impact ?? '?'}</span></td>
                      <td className={TD}><RiskStatusChip status={r.status} /></td>
                      <td className={`${TD} truncate`}>{r.owner ?? <span style={{ color: T.warning }}>No owner</span>}</td>
                      <td className={`${TD} tabular-nums`}>{r.review_date
                        ? <span style={{ color: r.overdue ? T.danger : T.ink2, fontWeight: r.overdue ? 600 : 400 }} title={r.overdue ? 'Past its review date' : undefined}>{dateOnly(r.review_date)}</span> : <Muted />}</td>
                      <td className={`${TD} truncate`}>{[r.system?.name, r.use_case ? `#${r.use_case.ticket_id} ${r.use_case.subject ?? ''}` : null].filter(Boolean).join(' · ') || <Muted>Not linked</Muted>}</td>
                      <td className={`${TD} truncate`} style={{ color: T.muted }}>{r.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!rows.length && <p className="m-0 px-3 py-4 text-[12.5px]" style={{ color: T.muted }}>No risk matches these filters.</p>}
            <Pager page={page} total={rows.length} setPage={setPage} />
          </>
        )}
      </Box>
      <RightSlidePanel isOpen={draft != null} onClose={() => setDraft(null)} width="w-full max-w-2xl"
        title={draft?.id != null ? draft.body.title : 'Add an AI risk'} subtitle={draft?.id != null && !canManage ? 'You can view this risk; changing it needs the AI governance manage permission.' : undefined}>
        {draft && <RiskForm key={draft.id ?? `new-${draft.from?.finding_key ?? ''}`} meta={meta} draft={draft} canManage={canManage} onDone={() => setDraft(null)} />}
      </RightSlidePanel>
    </div>
  );
}
