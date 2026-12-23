'use client';

/** PC usage rules (flag only): the rule settings (model allow-list, risky tools on production / PCI / internet-facing
 *  hosts, monthly budget, allowed AI services; the secrets-or-personal-data rule is shown and set on Data protection) and the sources with their approval
 *  and budget, both shown in Administration > AI guardrails; and Policy hits, the rule hits on the Observability
 *  dashboard (repeats of a rule in one session are one row) with their findings, a Help Desk ticket action and a CSV
 *  download (metadata only). */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Ticket } from 'lucide-react';
import apiClient from '@/lib/api';
import { T, focusRing } from '@/lib/interactive/tokens';
import { alertDialog } from '../../helpdesk/_confirm';
import { QK, RULE_LABEL, confirmHost, errText, getSettings, getSources, putSettings, putSource, ticketFor, type Filters, type Range, type RuleHit, type RuleKey, type Rules, type Source } from './_api';
import { APPROVAL_LABEL, aiTools, aiToolsKey, reviewHref, type AiApprovalStatus } from '../../assets/_ai/aiApi';
import { Box, DENSE, Empty, Failed, ItemLinks, Loading, SevChip, SourceMark, TD, TH, btn, input, primary, usd, when } from './_ui';

const lines = (v: string) => v.split(/[\n,]/).map((s) => s.trim()).filter(Boolean);

function Toggle({ on, set, label, disabled }: { on: boolean; set: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <label className="flex items-center gap-2 text-[12.5px] font-semibold" style={{ color: T.text }}>
      <input type="checkbox" checked={on} disabled={disabled} onChange={(e) => set(e.target.checked)} className={focusRing} /> {label}
    </label>
  );
}

export function RulesForm() {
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
    mutationFn: async () => {
      // the data-leak rule and the text settings belong to Data protection: sent back exactly as saved now (read fresh,
      // so a change made there since this page loaded is not undone)
      const d = await getSettings();
      const rules: Rules = { ...r!, model_allowlist: { ...r!.model_allowlist, models: lines(models) }, risky_tools: { ...r!.risky_tools, tools: lines(tools) },
        data_leak: d.rules.data_leak };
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
      <div className="flex flex-col gap-1 rounded-lg border p-3 text-[12.5px]" style={{ borderColor: T.border }} data-moved-to-data-protection>
        <span className="font-semibold" style={{ color: T.text }}>Secrets or personal data in prompts and tool calls: {r.data_leak.enabled ? 'on' : 'off'}</span>
        <span className="text-[11.5px]" style={{ color: T.muted }}>This rule, and saving and masking of chat text, are set on{' '}
          <Link href="/ai/data-protection" className="font-semibold hover:underline" style={{ color: T.base }}>Data protection</Link>.</span>
      </div>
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

function SourceRow({ s, canEdit, decided }: { s: Source; canEdit: boolean; decided?: AiApprovalStatus }) {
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
        {/* one place to decide: AI Observability > AI tools (ai_inventory approvals); here it is only shown */}
        <span className="block text-[12px]">{APPROVAL_LABEL[decided ?? s.approval ?? 'unreviewed']}</span>
        <Link href={s.catalogue_key ? reviewHref(s.catalogue_key) : '/ai/observability?tab=tools'} className="text-[11.5px] font-semibold hover:underline"
          style={{ color: T.base }} data-obs-source-decide>Decide in AI Observability → AI tools</Link>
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

const RULE_OPTIONS = [{ value: '', label: 'All rules' }, ...(Object.keys(RULE_LABEL) as RuleKey[]).map((k) => ({ value: k, label: RULE_LABEL[k] }))] as const;
type Evidence = { rows: RuleHit[]; total: number; by_rule: Record<string, number>; can_edit: boolean };
/** Hits of one rule in one session: one row (count, first and last time, the finding if any). Hits outside a session stay single. */
type HitGroup = { key: string; last: RuleHit; first_at: string; count: number; finding: RuleHit | undefined };

export function groupHits(rows: RuleHit[]): HitGroup[] {
  const m = new Map<string, HitGroup>();
  rows.forEach((h) => {
    const k = h.session_id ? `${h.rule}|${h.session_id}` : `hit${h.id}`;
    const g = m.get(k);
    m.set(k, g ? {
      ...g, count: g.count + 1, first_at: h.created_at < g.first_at ? h.created_at : g.first_at,
      last: h.created_at > g.last.created_at ? h : g.last, finding: g.finding ?? (h.finding_id ? h : undefined),
    } : { key: k, last: h, first_at: h.created_at, count: 1, finding: h.finding_id ? h : undefined });
  });
  return Array.from(m.values());
}

export function PolicyHits({ range, filters }: { range: Range; filters: Filters }) {
  const qc = useQueryClient();
  const [rule, setRule] = useState<string>('');
  const params = { range, rule: rule || undefined, host_id: filters.host_id, source_id: filters.source_id };
  const q = useQuery({ queryKey: ['ai-obs', 'evidence', params], queryFn: async () => (await apiClient.get<Evidence>('/ai-observability/evidence', { params })).data });
  const groups = useMemo(() => groupHits(q.data?.rows ?? []), [q.data]);
  const ticket = useMutation({
    mutationFn: (id: number) => ticketFor(id),
    onSuccess: async (r) => { qc.invalidateQueries({ queryKey: ['ai-obs', 'evidence'] }); await alertDialog(r?.created === false ? 'This finding already has a Help Desk ticket.' : 'Help Desk ticket created.', 'Help Desk'); },
    onError: (e) => alertDialog(errText(e, 'create a ticket for')),
  });
  const download = async () => {
    const r = await apiClient.get('/ai-observability/evidence', { params: { ...params, format: 'csv' }, responseType: 'blob' });
    const url = URL.createObjectURL(r.data as Blob);
    const a = Object.assign(document.createElement('a'), { href: url, download: 'ai-observability-evidence.csv' });
    a.click();
    URL.revokeObjectURL(url);
  };
  const link = 'font-semibold hover:underline';
  return (
    <Box title="Policy hits" data-obs-policy-hits=""
      sub={`What the PC usage rules flagged (flag only, nothing is blocked). Repeats of a rule in one session are one row.${q.data ? ` ${q.data.total.toLocaleString()} hit${q.data.total === 1 ? '' : 's'}.` : ''}`}
      right={<div className="flex flex-wrap items-center gap-2">
        <select value={rule} onChange={(e) => setRule(e.target.value)} className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }} aria-label="Rule">
          {RULE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
        <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => download().catch(() => alertDialog('Could not download the evidence.'))}>
          <Download size={13} className="mr-1 inline" aria-hidden />CSV</button>
        <Link href="/admin/ai-guardrails#pc-usage-rules" className={`${btn} ${focusRing}`} style={{ borderColor: T.border, color: T.ink2 }}>Rules</Link>
      </div>}>
      {q.isLoading ? <Loading what="the policy hits" /> : q.isError || !q.data ? <Failed message="Could not load the policy hits." onRetry={() => q.refetch()} /> : groups.length === 0 ? (
        <Empty title="No policy hits in this range">Nothing your PC usage rules flag was seen.</Empty>
      ) : (
        <div className="max-h-[440px] overflow-auto">
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH}>Last seen</th><th className={TH}>Rule</th><th className={TH}>Severity</th><th className={TH}>Where</th><th className={TH}>Detail</th>
              <th className={`${TH} text-right`}>Times</th><th className={TH}>Finding</th><th className={TH} /></tr></thead>
            <tbody>{groups.map(({ key, last: h, first_at, count, finding }) => (
              <tr key={key} className="border-t" style={{ borderColor: T.line }} data-obs-hit-group={count}>
                <td className={`${TD} whitespace-nowrap`}>{when(h.created_at)}</td>
                <td className={`${TD} font-semibold`}>{RULE_LABEL[h.rule] ?? h.rule}</td>
                <td className={TD}><SevChip severity={h.severity} /></td>
                <td className={TD}>
                  <span className="block font-semibold">{h.source ?? '—'}</span>
                  <ItemLinks aiItemRef={h.ai_item_ref} hostId={h.host_asset_id} hostName={h.host_name} />
                </td>
                <td className={`${TD} max-w-[380px]`}>
                  {h.detail}
                  {h.session_id && <Link href={`/ai/observability/sessions/${h.session_id}`} className={`ml-1 ${link}`} style={{ color: T.base }}>Session</Link>}
                </td>
                <td className={`${TD} text-right tabular-nums`} title={count > 1 ? `First ${when(first_at)}` : undefined}>{count.toLocaleString()}</td>
                <td className={TD}>{finding?.finding_id
                  ? <Link href={`/vulnerabilities/${finding.finding_id}`} className={link} style={{ color: T.base }}>{finding.finding_status ?? 'open'}</Link>
                  : <span style={{ color: T.faint }} title="Findings are raised on the host or AI item; this source is not matched to an asset">no host</span>}</td>
                <td className={`${TD} text-right`}>{finding?.finding_id && q.data.can_edit && (
                  <button type="button" className={btn} style={{ borderColor: T.border }} disabled={ticket.isPending} onClick={() => ticket.mutate(finding.finding_id as number)}>
                    <Ticket size={13} className="mr-1 inline" aria-hidden />Ticket</button>)}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
    </Box>
  );
}

/** Every app sending usage data, with its approval, its own monthly budget and its host link. */
export function SourcesBox() {
  const src = useQuery({ queryKey: QK.sources, queryFn: getSources });
  // the organization-wide decision per app, from the one approval store (ai_inventory), shown read-only
  const tools = useQuery({ queryKey: aiToolsKey, queryFn: aiTools });
  const decided = useMemo(() => new Map((tools.data ?? []).map((t) => [t.key, t.decision.status])), [tools.data]);
  return (
    <Box title="Apps and their budgets" sub="Every AI app sending usage data. Approve or reject an app in AI Observability > AI tools; an app's own budget beats the rule default.">
      {src.isLoading ? <Loading what="the sources" /> : src.isError || !src.data ? <Failed message="Could not load the sources." onRetry={() => src.refetch()} /> : src.data.sources.length === 0 ? (
        <Empty title="No apps yet">An app appears with its first usage data.</Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH}>Source</th><th className={TH}>AI item and host</th><th className={TH}>Models</th><th className={TH}>Approval</th>
              <th className={`${TH} text-right`}>This month</th><th className={TH}>Budget / month</th><th className={TH}>Last seen</th></tr></thead>
            <tbody>{src.data.sources.map((s) => <SourceRow key={s.id} s={s} canEdit={src.data.can_edit} decided={s.catalogue_key ? decided.get(s.catalogue_key) : undefined} />)}</tbody>
          </table>
        </div>
      )}
    </Box>
  );
}
