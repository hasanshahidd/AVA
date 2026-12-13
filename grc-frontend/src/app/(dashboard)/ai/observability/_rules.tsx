'use client';

/** Rules & findings: the four governance rules (model allow-list, risky tools on production / PCI / internet-facing
 *  hosts, secrets or personal data in prompts, monthly budget), the sources with their approval and budget, and the
 *  rule hits as evidence with their findings, a Help Desk ticket action and a CSV download (metadata only). */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Ticket } from 'lucide-react';
import apiClient from '@/lib/api';
import { T, focusRing } from '@/lib/interactive/tokens';
import { alertDialog } from '../../helpdesk/_confirm';
import { QK, RULE_LABEL, confirmHost, errText, getEvidence, getSettings, getSources, putSettings, putSource, ticketFor, type RuleKey, type Rules, type Source } from './_api';
import { Box, DENSE, Empty, Failed, ItemLinks, Loading, Segmented, SevChip, SourceMark, TD, TH, btn, input, primary, usd, when } from './_ui';

const lines = (v: string) => v.split(/[\n,]/).map((s) => s.trim()).filter(Boolean);

function Toggle({ on, set, label, disabled }: { on: boolean; set: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <label className="flex items-center gap-2 text-[12.5px] font-semibold" style={{ color: T.text }}>
      <input type="checkbox" checked={on} disabled={disabled} onChange={(e) => set(e.target.checked)} className={focusRing} /> {label}
    </label>
  );
}

function RulesForm() {
  const qc = useQueryClient();
  const s = useQuery({ queryKey: QK.settings, queryFn: getSettings });
  const [r, setR] = useState<Rules | null>(null);
  const [models, setModels] = useState('');
  const [tools, setTools] = useState('');
  useEffect(() => {
    if (!s.data) return;
    setR({ ...s.data.rules, ai_service: s.data.rules.ai_service ?? { enabled: true, approved: [] } });   // an older server has no such rule
    setModels(s.data.rules.model_allowlist.models.join('\n'));
    setTools(s.data.rules.risky_tools.tools.join('\n'));
  }, [s.data]);
  const save = useMutation({
    mutationFn: () => {
      const d = s.data!;
      const rules: Rules = { ...r!, model_allowlist: { ...r!.model_allowlist, models: lines(models) }, risky_tools: { ...r!.risky_tools, tools: lines(tools) } };
      return putSettings({ capture_text: d.capture_text, pii_mask: d.pii_mask, retention_days: d.retention_days, payload_retention_days: d.payload_retention_days, rules });
    },
    onSuccess: (d) => qc.setQueryData(QK.settings, d),
  });
  if (s.isLoading || !r) return <Loading what="the rules" />;
  if (s.isError || !s.data) return <Failed message="Could not load the rules." onRetry={() => s.refetch()} />;
  const ro = !s.data.can_edit;
  const set = <K extends keyof Rules>(k: K, v: Partial<Rules[K]>) => setR((x) => (x ? { ...x, [k]: { ...x[k], ...v } } : x));
  const field = `${input} ${focusRing} w-full font-mono text-[12px]`;
  return (
    <form className="grid gap-3 p-4 lg:grid-cols-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }} data-obs-rules>
      {save.isError && <div className="lg:col-span-2"><Failed message={errText(save.error)} /></div>}
      <fieldset className="flex flex-col gap-2 rounded-lg border p-3" style={{ borderColor: T.border }}>
        <Toggle on={r.model_allowlist.enabled} set={(v) => set('model_allowlist', { enabled: v })} label="Only allow these models" disabled={ro} />
        <textarea className={field} style={{ borderColor: T.border }} rows={4} value={models} disabled={ro || !r.model_allowlist.enabled} onChange={(e) => setModels(e.target.value)}
          placeholder={'claude-sonnet-*\ngpt-4o-mini'} aria-label="Allowed models" />
        <p className="text-[11.5px]" style={{ color: T.muted }}>One per line; * matches anything (claude-*). A model call to any other model is a medium finding.</p>
      </fieldset>
      <fieldset className="flex flex-col gap-2 rounded-lg border p-3" style={{ borderColor: T.border }}>
        <Toggle on={r.risky_tools.enabled} set={(v) => set('risky_tools', { enabled: v })} label="Risky tools on sensitive hosts" disabled={ro} />
        <textarea className={field} style={{ borderColor: T.border }} rows={4} value={tools} disabled={ro || !r.risky_tools.enabled} onChange={(e) => setTools(e.target.value)} aria-label="Risky tools" />
        <p className="text-[11.5px]" style={{ color: T.muted }}>Shell and file-write tools run by an agent on a production, PCI-scope or internet-facing host (from the asset record) are a high finding.</p>
      </fieldset>
      <fieldset className="flex flex-col gap-2 rounded-lg border p-3" style={{ borderColor: T.border }}>
        <Toggle on={r.data_leak.enabled} set={(v) => set('data_leak', { enabled: v })} label="Secrets or personal data in prompts and tool calls" disabled={ro} />
        <p className="text-[11.5px]" style={{ color: T.muted }}>Checked on every step even with text capture off; the text itself is never kept by this rule. A high finding.</p>
      </fieldset>
      <fieldset className="flex flex-col gap-2 rounded-lg border p-3" style={{ borderColor: T.border }}>
        <Toggle on={r.budget.enabled} set={(v) => set('budget', { enabled: v })} label="Monthly budget per source" disabled={ro} />
        <label className="flex items-center gap-2 text-[12.5px]">US$
          <input type="number" min={0} step="0.01" className={`${input} ${focusRing} w-32`} style={{ borderColor: T.border }} disabled={ro || !r.budget.enabled}
            value={r.budget.usd_per_month ?? ''} onChange={(e) => set('budget', { usd_per_month: e.target.value === '' ? null : Number(e.target.value) })} aria-label="Budget per month" /> per source per month
        </label>
        <p className="text-[11.5px]" style={{ color: T.muted }}>A source&apos;s own budget (below) wins. One medium finding per source per month.</p>
      </fieldset>
      <fieldset className="flex flex-col gap-2 rounded-lg border p-3 lg:col-span-2" style={{ borderColor: T.border }} data-obs-rule-ai-service>
        <Toggle on={r.ai_service.enabled} set={(v) => set('ai_service', { enabled: v })} label="Only these AI services (network)" disabled={ro} />
        <div className="grid gap-x-3 gap-y-1 sm:grid-cols-2 lg:grid-cols-4" role="group" aria-label="Approved AI services">
          {(s.data.fixed.ai_services ?? []).map((svc) => (
            <label key={svc.key} className="flex items-center gap-1.5 text-[12px]" style={{ color: T.text }}>
              <input type="checkbox" className={focusRing} disabled={ro || !r.ai_service.enabled} checked={r.ai_service.approved.includes(svc.key)}
                onChange={(e) => set('ai_service', { approved: e.target.checked ? [...r.ai_service.approved, svc.key] : r.ai_service.approved.filter((k) => k !== svc.key) })} />
              {svc.name}
            </label>
          ))}
        </div>
        <p className="text-[11.5px]" style={{ color: T.muted }}>A PC that talks to an AI service not ticked here is a medium finding (one per host and service per day), seen from its network connections by the agent or the agentless scan. Nothing ticked: the rule is off.</p>
      </fieldset>
      {!ro && <div className="lg:col-span-2"><button type="submit" className={primary} style={{ background: T.base }} disabled={save.isPending}>{save.isSuccess ? 'Saved' : 'Save rules'}</button></div>}
    </form>
  );
}

function SourceRow({ s, canEdit }: { s: Source; canEdit: boolean }) {
  const qc = useQueryClient();
  const [budget, setBudget] = useState(s.budget_usd == null ? '' : String(s.budget_usd));
  const save = useMutation({
    mutationFn: (body: { approval?: string; budget_usd?: number }) => putSource(s.id, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: QK.sources }),
    onError: (e) => alertDialog(errText(e)),
  });
  const confirm = useMutation({
    mutationFn: () => confirmHost(s.id),
    onSuccess: () => qc.invalidateQueries({ queryKey: QK.sources }),
    onError: (e) => alertDialog(errText(e)),
  });
  return (
    <tr className="border-t" style={{ borderColor: T.line }} data-obs-source={s.id}>
      <td className={TD}>
        <span className="flex items-center gap-2"><SourceMark catalogueKey={s.catalogue_key} name={s.label} />
          <span className="min-w-0"><span className="block truncate font-semibold">{s.label}</span>
            <span className="block truncate text-[11px]" style={{ color: T.muted }}>{s.service_name}{s.service_version ? ` ${s.service_version}` : ''}{s.stream ? ` · stream ${s.stream}` : ''}</span>
            {s.texts_unscanned > 0 && <span className="block text-[11px]" style={{ color: T.warning }} data-obs-unscanned={s.texts_unscanned}
              title="Texts past an export batch's scan budget are not checked for secrets or personal data and are not kept.">
              {s.texts_unscanned.toLocaleString()} text(s) not scanned (budget), last {when(s.unscanned_at)}</span>}</span></span>
      </td>
      <td className={TD}>
        <ItemLinks aiItemRef={s.ai_item_ref} hostId={s.host_asset_id} hostName={s.host_asset_name ?? s.host_name} />
        {s.host_link === 'confirmed' && <span className="block text-[11px]" style={{ color: T.muted }}>Host confirmed{s.host_link_by ? ` by ${s.host_link_by}` : ''}</span>}
        {!s.host_asset_id && s.suggested_host_id && (
          <span className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11.5px]" style={{ color: T.muted }} data-obs-suggested-host={s.suggested_host_id}>
            Reports host <b style={{ color: T.text }}>{s.suggested_host_name}</b>, not confirmed: no AI item or host finding until it is.
            {canEdit && <button type="button" className={`${btn} !py-0.5`} style={{ borderColor: T.border }} disabled={confirm.isPending}
              onClick={() => confirm.mutate()}>Confirm host</button>}
          </span>
        )}
      </td>
      <td className={`${TD} max-w-[220px] truncate`} title={s.models.join(', ')}>{s.models.join(', ') || '—'}</td>
      <td className={TD}>
        {s.registered ? <span className="text-[11.5px]" style={{ color: T.muted }}>In AI inventory</span> : canEdit ? (
          <select value={s.approval ?? 'unreviewed'} onChange={(e) => save.mutate({ approval: e.target.value })} className={`rounded-md border bg-white px-1.5 py-0.5 text-[12px] ${focusRing}`}
            style={{ borderColor: T.border }} aria-label={`Approval of ${s.label}`}>
            <option value="unreviewed">Not reviewed</option><option value="approved">Approved</option><option value="rejected">Rejected</option>
          </select>
        ) : <span className="text-[12px]">{s.approval ?? 'unreviewed'}</span>}
      </td>
      <td className={`${TD} text-right tabular-nums`}>{usd(s.month_cost_usd)}</td>
      <td className={TD}>
        {canEdit ? (
          <form className="flex items-center gap-1" onSubmit={(e) => { e.preventDefault(); save.mutate({ budget_usd: budget === '' ? 0 : Number(budget) }); }}>
            <input type="number" min={0} step="0.01" value={budget} onChange={(e) => setBudget(e.target.value)} placeholder="rule default" aria-label={`Budget of ${s.label}`}
              className={`${input} ${focusRing} w-24 !py-0.5 text-[12px]`} style={{ borderColor: T.border }} />
            <button type="submit" className={`${btn} !py-0.5`} style={{ borderColor: T.border }} disabled={save.isPending}>Set</button>
          </form>
        ) : usd(s.budget_usd)}
      </td>
      <td className={`${TD} whitespace-nowrap`}>{when(s.last_seen)}</td>
    </tr>
  );
}

const RULE_OPTIONS = [{ value: '', label: 'All' }, ...(Object.keys(RULE_LABEL) as RuleKey[]).map((k) => ({ value: k, label: RULE_LABEL[k] }))] as const;
const EV_RANGES = [{ value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }, { value: '', label: 'All kept' }] as const;

function Evidence() {
  const qc = useQueryClient();
  const [rule, setRule] = useState<string>('');
  const [range, setRange] = useState<string>('30d');
  const q = useQuery({ queryKey: QK.evidence(range, rule), queryFn: () => getEvidence(range, rule) });
  const ticket = useMutation({
    mutationFn: (id: number) => ticketFor(id),
    onSuccess: async (r) => { qc.invalidateQueries({ queryKey: ['ai-obs', 'evidence'] }); await alertDialog(r?.created === false ? 'This finding already has a Help Desk ticket.' : 'Help Desk ticket created.', 'Help Desk'); },
    onError: (e) => alertDialog(errText(e, 'create a ticket for')),
  });
  const download = async () => {
    const r = await apiClient.get('/ai-observability/evidence', { params: { range: range || undefined, rule: rule || undefined, format: 'csv' }, responseType: 'blob' });
    const url = URL.createObjectURL(r.data as Blob);
    const a = Object.assign(document.createElement('a'), { href: url, download: 'ai-observability-evidence.csv' });
    a.click();
    URL.revokeObjectURL(url);
  };
  return (
    <Box title="Rule hits and findings" sub="Metadata only: never the prompt or reply text. Also in Reports as the AI observability evidence dataset."
      right={<div className="flex flex-wrap items-center gap-2">
        <select value={rule} onChange={(e) => setRule(e.target.value)} className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }} aria-label="Rule">
          {RULE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
        <Segmented label="Range" value={range} options={EV_RANGES} onChange={setRange} />
        <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => download().catch(() => alertDialog('Could not download the evidence.'))}>
          <Download size={13} className="mr-1 inline" aria-hidden />CSV</button>
      </div>}>
      {q.isLoading ? <Loading what="the evidence" /> : q.isError || !q.data ? <Failed message="Could not load the evidence." onRetry={() => q.refetch()} /> : q.data.rows.length === 0 ? (
        <Empty title="No rule hits">Nothing your rules disallow was seen in this range.</Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH}>When</th><th className={TH}>Rule</th><th className={TH}>Severity</th><th className={TH}>Source</th><th className={TH}>Detail</th><th className={TH}>Finding</th><th className={TH} /></tr></thead>
            <tbody>{q.data.rows.map((h) => (
              <tr key={h.id} className="border-t" style={{ borderColor: T.line }}>
                <td className={`${TD} whitespace-nowrap`}>{when(h.created_at)}</td>
                <td className={`${TD} font-semibold`}>{RULE_LABEL[h.rule]}</td>
                <td className={TD}><SevChip severity={h.severity} /></td>
                <td className={TD}>
                  <span className="block font-semibold">{h.source ?? '—'}</span>
                  <ItemLinks aiItemRef={h.ai_item_ref} hostId={h.host_asset_id} hostName={h.host_name} />
                </td>
                <td className={`${TD} max-w-[380px]`}>
                  {h.detail}
                  {h.session_id && <Link href={`/ai/observability/sessions/${h.session_id}`} className="ml-1 font-semibold hover:underline" style={{ color: T.base }}>Session</Link>}
                </td>
                <td className={TD}>{h.finding_id
                  ? <Link href={`/vulnerabilities/${h.finding_id}`} className="font-semibold hover:underline" style={{ color: T.base }}>{h.finding_status ?? 'open'}</Link>
                  : <span style={{ color: T.faint }} title="Findings are raised on the host or AI item; this source is not matched to an asset">no host</span>}</td>
                <td className={`${TD} text-right`}>{h.finding_id && q.data.can_edit && (
                  <button type="button" className={btn} style={{ borderColor: T.border }} disabled={ticket.isPending} onClick={() => ticket.mutate(h.finding_id as number)}>
                    <Ticket size={13} className="mr-1 inline" aria-hidden />Ticket</button>)}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
    </Box>
  );
}

export function RulesTab() {
  const src = useQuery({ queryKey: QK.sources, queryFn: getSources });
  return (
    <div className="flex flex-col gap-3">
      <Box title="Governance rules" sub="What is allowed. A hit raises a finding on the AI item and its host, like every other AI finding."><RulesForm /></Box>
      <Evidence />
      <Box title="Sources" sub="Every tool or app sending telemetry. Unregistered ones are AI items waiting for approval.">
        {src.isLoading ? <Loading what="the sources" /> : src.isError || !src.data ? <Failed message="Could not load the sources." onRetry={() => src.refetch()} /> : src.data.sources.length === 0 ? (
          <Empty title="No sources yet">A source appears with its first export batch.</Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className={`w-full ${DENSE}`}>
              <thead><tr><th className={TH}>Source</th><th className={TH}>AI item and host</th><th className={TH}>Models</th><th className={TH}>Approval</th>
                <th className={`${TH} text-right`}>This month</th><th className={TH}>Budget / month</th><th className={TH}>Last seen</th></tr></thead>
              <tbody>{src.data.sources.map((s) => <SourceRow key={s.id} s={s} canEdit={src.data.can_edit} />)}</tbody>
            </table>
          </div>
        )}
      </Box>
    </div>
  );
}
