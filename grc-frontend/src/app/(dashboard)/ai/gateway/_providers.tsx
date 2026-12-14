'use client';

/** AI gateway > Providers (plan §8.21, was Administration > AI model connections): the model providers LLM evaluations and the AI gateway call
 *  (/ai-models/connections; Test = one real 1-token request). Keys never come back from the server: only their last
 *  four characters; a blank key keeps the saved one. ?from_item={host_id}:{key} opens the form prefilled from an AI
 *  inventory item (the "Create model connection" button on the AI item panel). Model prices (/ai-models/prices). */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { KeyRound, Plus, PlugZap, Sparkles } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing, T } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { confirmDialog } from '../../helpdesk/_confirm';
import { KeyWatch, WhereUsedPanel, useRefreshKeys } from './_key_usage';

type Provider = { key: string; label: string; self_hosted: boolean; default_url: string | null };
type Conn = {
  id: number; name: string; provider: string; provider_label: string; base_url: string; api_version: string | null;
  api_key_set: boolean; api_key_hint: string | null; models: string[]; allow_private_network: boolean;
  source: 'manual' | 'ai_inventory' | 'caiva'; caiva_key?: boolean; ai_item_ref: string | null; updated_at: string | null;
  watch_usage: boolean; usage_key_set: boolean; usage_key_hint: string | null;
};
type ListView = { connections: Conn[]; providers: Provider[]; can_edit: boolean };
type Draft = {
  name: string; provider: string; base_url: string | null; api_version: string | null; models: string[];
  allow_private_network: boolean; source?: string; ai_item_ref?: string | null; notes?: string[];
};
type Form = { id: number | null; name: string; provider: string; base_url: string; api_version: string; api_key: string;
  models: string; allow_private_network: boolean; ai_item_ref: string | null; notes: string[];
  /** the saved key's last four ('' when too short to show); null when no key is saved */
  hint: string | null };
type TestResult = { ok: boolean; message: string; model: string | null; latency_ms: number | null };
type Price = { provider: string; model: string; input: number; output: number; as_of: string; updated_by?: string | null };

const KEY = ['ai-models', 'connections'];
const PKEY = ['ai-models', 'prices'];
const blank = (): Form => ({ id: null, name: '', provider: 'openai', base_url: '', api_version: '', api_key: '', models: '',
  allow_private_network: false, ai_item_ref: null, notes: [], hint: null });
const fromConn = (c: Conn): Form => ({ id: c.id, name: c.name, provider: c.provider, base_url: c.base_url, api_version: c.api_version ?? '',
  api_key: '', models: c.models.join('\n'), allow_private_network: c.allow_private_network, ai_item_ref: c.ai_item_ref, notes: [],
  hint: c.api_key_set ? c.api_key_hint ?? '' : null });
const fromDraft = (d: Draft): Form => ({ ...blank(), name: d.name, provider: d.provider, base_url: d.base_url ?? '', api_version: d.api_version ?? '',
  models: d.models.join('\n'), allow_private_network: d.allow_private_network, ai_item_ref: d.ai_item_ref ?? null, notes: d.notes ?? [] });
const body = (f: Form) => ({
  name: f.name.trim(), provider: f.provider, base_url: f.base_url.trim() || null,
  api_version: f.provider === 'azure_openai' ? f.api_version.trim() || null : null,
  models: f.models.split(/[\n,]/).map((m) => m.trim()).filter(Boolean), allow_private_network: f.allow_private_network,
  ...(f.api_key.trim() ? { api_key: f.api_key.trim() } : {}),
  ...(f.id == null && f.ai_item_ref ? { ai_item_ref: f.ai_item_ref } : {}),
});
const errText = (e: unknown, what = 'save') => {
  const r = (e as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  if (r?.status === 403) return `You need the permission to ${what} AI provider accounts.`;
  return typeof r?.data?.detail === 'string' ? r.data.detail : `Could not ${what}. Please try again.`;
};
const label = 'flex flex-col gap-1 text-[12px] font-semibold';
const input = 'rounded-md border px-2.5 py-1.5 text-[13px] font-normal disabled:cursor-not-allowed disabled:bg-[#F6F7FB]';
const btn = 'rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50';
const TD = 'px-3 py-2 align-top text-[12px] text-[#334155]';

function TestLine({ t }: { t: TestResult }) {
  return (
    <p role="status" data-test-result={t.ok ? 'ok' : 'error'} className="rounded-md border px-3 py-2 text-[12.5px]"
      style={{ borderColor: t.ok ? '#A7F3D0' : '#FECACA', background: t.ok ? '#ECFDF5' : '#FEF2F2', color: t.ok ? T.success : T.danger }}>
      <b>{t.ok ? 'OK' : 'Failed'}</b>{t.model ? ` (${t.model})` : ''}: {t.message}
    </p>
  );
}

type LatestEval = { id: number; name: string; gate: 'pass' | 'fail' | 'incomplete' | null; pass_rate: number | null; completed_at: string | null; target: { model: string } };

/** The latest completed LLM evaluation of each model of this connection (F17, /ai/evaluations/latest). Hidden without
 *  the AI governance view permission. */
function LatestEvaluations({ connectionId }: { connectionId: number }) {
  const q = useQuery({
    queryKey: ['ai-evals', 'latest', connectionId], retry: false,
    queryFn: async () => (await apiClient.get<{ evaluations: LatestEval[] }>('/ai/evaluations/latest', { params: { connection_id: connectionId } })).data.evaluations,
  });
  if (q.isError && (q.error as { response?: { status?: number } })?.response?.status === 403) return null;
  const tone = { pass: [T.success, '#ECFDF5', 'Passed'], fail: [T.danger, '#FDECEC', 'Failed'], incomplete: [T.warning, '#FEF4E4', 'Incomplete'] } as const;
  return (
    <div className="flex flex-col gap-1.5 border-t pt-3" style={{ borderColor: T.border }} data-ai-latest-evaluations>
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12px] font-semibold" style={{ color: T.ink2 }}>Latest LLM evaluations</span>
        <Link href={`/ai/evaluations/new?target=${connectionId}`} className={`text-[11.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Evaluate a model</Link>
      </div>
      {q.isLoading && <p className="text-[12px]" style={{ color: T.muted }}>Loading…</p>}
      {q.isError && <p className="text-[12px]" style={{ color: T.danger }}>Could not load the evaluations.</p>}
      {q.data && !q.data.length && <p className="text-[12px]" style={{ color: T.muted }}>No model of this connection has been evaluated yet.</p>}
      {q.data?.map((e) => {
        const [ink, bg, word] = tone[e.gate ?? 'incomplete'];
        return (
          <Link key={e.id} href={`/ai/evaluations/${e.id}`} className={`flex items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-[12px] hover:bg-[#F7FAFC] ${focusRing}`} style={{ borderColor: T.border }}>
            <span className="min-w-0"><span className="font-mono" style={{ color: T.text, overflowWrap: 'anywhere' }}>{e.target.model}</span>
              <span className="ml-1.5" style={{ color: T.muted }}>{e.name}</span></span>
            <span className="shrink-0 rounded-full px-2 py-[1px] text-[10.5px] font-semibold" style={{ color: ink, background: bg }}>
              {word}{e.pass_rate != null ? ` · ${Math.round(e.pass_rate * 100)}%` : ''}
            </span>
          </Link>
        );
      })}
    </div>
  );
}

function ConnectionForm({ f, conn, providers, ro, onClose, onSaved, onWhere }: {
  f: Form; conn: Conn | null; providers: Provider[]; ro: boolean; onClose: () => void; onSaved: (c: Conn | null) => void; onWhere: (id: number) => void;
}) {
  const [form, setForm] = useState<Form>(f);
  const [base, setBase] = useState<Form>(f);   // as last saved: a saved key stays only for the same provider and address
  const [busy, setBusy] = useState<'' | 'save' | 'test' | 'list' | 'delete'>('');
  const [msg, setMsg] = useState<string | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const set = (patch: Partial<Form>) => { setForm({ ...form, ...patch }); setMsg(null); };
  const p = providers.find((x) => x.key === form.provider);
  const saved = form.id != null;
  const save = async () => {
    setBusy('save'); setMsg(null);
    try {
      const c = saved ? (await apiClient.put<Conn>(`/ai-models/connections/${form.id}`, body(form))).data
        : (await apiClient.post<Conn>('/ai-models/connections', body(form))).data;
      setForm(fromConn(c)); setBase(fromConn(c)); onSaved(c); setMsg('Saved.');
    } catch (e) { setMsg(errText(e)); } finally { setBusy(''); }
  };
  const runTest = async () => {
    setBusy('test'); setTest(null);
    const model = body(form).models[0];
    try { setTest((await apiClient.post<TestResult>(`/ai-models/connections/${form.id}/test`, model ? { model } : {})).data); }
    catch (e) { setTest({ ok: false, message: errText(e, 'test'), model: null, latency_ms: null }); } finally { setBusy(''); }
  };
  const listModels = async () => {
    setBusy('list'); setMsg(null);
    try {
      const d = (await apiClient.get<{ models: string[]; listed: boolean; message: string | null }>(`/ai-models/connections/${form.id}/models`)).data;
      if (d.listed) setForm({ ...form, models: d.models.join('\n') }); else setMsg(d.message ?? 'The service lists no models.');
    } catch (e) { setMsg(errText(e, 'list the models of')); } finally { setBusy(''); }
  };
  const remove = async () => {
    const ok = await confirmDialog({ title: `Delete "${base.name}"?`, danger: true, confirmLabel: 'Delete connection',
      message: 'The connection and its saved key are removed from CAIVA. Anything that calls this connection needs another one.' });
    if (!ok) return;
    setBusy('delete');
    try { await apiClient.delete(`/ai-models/connections/${form.id}`); onSaved(null); onClose(); }
    catch (e) { setMsg(errText(e, 'delete')); setBusy(''); }
  };
  const removeKey = async () => {
    const ok = await confirmDialog({ title: 'Remove the saved API key?', danger: true, confirmLabel: 'Remove key',
      message: `The key of "${base.name}" is deleted from CAIVA. Calls through this connection fail until a key is entered again.` });
    if (!ok) return;
    setBusy('save'); setMsg(null);
    try {   // the saved connection as it is, with an empty key: the API removes it (and audits it)
      const c = (await apiClient.put<Conn>(`/ai-models/connections/${base.id}`, { ...body(base), api_key: '' })).data;
      setForm({ ...form, hint: null, api_key: '' }); setBase(fromConn(c)); onSaved(c); setMsg('Saved.');
    } catch (e) { setMsg(errText(e, 'remove the key of')); } finally { setBusy(''); }
  };
  const keeps = base.hint != null && base.provider === form.provider && base.base_url === form.base_url.trim().replace(/\/+$/, '');
  const httpKey = form.base_url.trim().startsWith('http://') && (!!form.api_key.trim() || keeps);
  return (
    <RightSlidePanel isOpen onClose={onClose} title={saved ? form.name || 'Connection' : 'New model connection'}
      subtitle={form.ai_item_ref ? 'Made from an AI inventory item' : undefined} width="w-full max-w-xl"
      footer={(
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap gap-2">
            {saved && !ro && conn?.source !== 'caiva' && (
              <button type="button" onClick={remove} disabled={!!busy} data-action="delete" className={btn}
                style={{ borderColor: T.border, color: T.danger }}>
                {busy === 'delete' ? 'Deleting…' : 'Delete'}
              </button>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={onClose} className={btn} style={{ borderColor: T.border, color: T.ink2 }}>Close</button>
            <button type="button" disabled={ro || !!busy} onClick={save} data-action="save"
              className="rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50" style={{ background: T.base }}>
              {busy === 'save' ? 'Saving…' : 'Save'}
            </button>
          </div>
        </div>
      )}>
      <div className="flex flex-col gap-3" style={{ color: T.ink2 }} data-ai-model-form>
        {form.notes.map((n) => <p key={n} className="rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }}>{n}</p>)}
        <label className={label}>Name
          <input value={form.name} disabled={ro} onChange={(e) => set({ name: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }} data-field="name" autoComplete="off" />
        </label>
        <label className={label}>Provider
          <select value={form.provider} disabled={ro} onChange={(e) => set({ provider: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }} data-field="provider">
            {providers.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
          </select>
        </label>
        <label className={label}>{form.provider === 'azure_openai' ? 'Endpoint' : 'Base URL'}
          <input value={form.base_url} disabled={ro} onChange={(e) => set({ base_url: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }}
            placeholder={p?.default_url ?? (form.provider === 'azure_openai' ? 'https://my-resource.openai.azure.com' : 'http://10.20.0.15:11434')} data-field="base_url" autoComplete="off" />
          {p?.default_url && <span className="text-[11px] font-normal" style={{ color: T.muted }}>Leave blank for {p.default_url}</span>}
        </label>
        {form.provider === 'azure_openai' && (
          <label className={label}>API version
            <input value={form.api_version} disabled={ro} onChange={(e) => set({ api_version: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }} placeholder="2024-10-21" data-field="api_version" autoComplete="off" />
          </label>
        )}
        <label className={label}>API key
          <input type="password" value={form.api_key} disabled={ro} onChange={(e) => set({ api_key: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }}
            placeholder={keeps ? `Saved key ••••${base.hint}: leave blank to keep it` : p?.self_hosted ? 'Optional for a server that takes no key' : 'Paste the API key'}
            data-field="api_key" autoComplete="new-password" spellCheck={false} />
          {httpKey && <span className="text-[11px] font-normal" style={{ color: T.warning }}>An http:// address sends the key and the prompts unencrypted.</span>}
          {saved && base.hint != null && !ro && (
            <button type="button" onClick={removeKey} disabled={!!busy} data-action="remove-key" className={`${btn} self-start`}
              style={{ borderColor: T.border, color: T.danger }}>Remove saved key</button>
          )}
        </label>
        <label className={label}>{form.provider === 'azure_openai' ? 'Deployment names' : 'Models'} (one per line)
          <textarea value={form.models} disabled={ro} onChange={(e) => set({ models: e.target.value })} rows={4} className={`${input} font-mono`} style={{ borderColor: T.border, color: T.text }} data-field="models" />
          {saved && form.provider !== 'azure_openai' && (
            <button type="button" onClick={listModels} disabled={ro || !!busy} className={`${btn} self-start`} style={{ borderColor: T.border, color: T.base }} data-action="list-models">
              {busy === 'list' ? 'Listing…' : 'Fill from the service'}
            </button>
          )}
        </label>
        <label className="flex items-start gap-2 text-[12.5px]">
          <input type="checkbox" checked={form.allow_private_network} disabled={ro} onChange={(e) => set({ allow_private_network: e.target.checked })} data-field="allow_private_network" className="mt-0.5" />
          <span>Allow private network addresses (a model server on the LAN, such as Ollama or LM Studio). Cloud metadata and link-local addresses are always refused.</span>
        </label>
        {msg && <p role="status" className="text-[12px] font-semibold" style={{ color: msg === 'Saved.' ? T.success : T.danger }}>{msg}</p>}
        {saved && (
          <div className="flex flex-col gap-2 border-t pt-3" style={{ borderColor: T.border }}>
            <button type="button" onClick={runTest} disabled={ro || !!busy} data-action="test" className={`${btn} inline-flex items-center gap-1.5 self-start`} style={{ borderColor: T.base, color: T.base }}>
              <PlugZap size={14} aria-hidden /> {busy === 'test' ? 'Testing…' : 'Test connection'}
            </button>
            {test && <TestLine t={test} />}
          </div>
        )}
        {saved && conn && conn.id === form.id && (
          <KeyWatch key={`${conn.id}-${conn.watch_usage}-${conn.usage_key_hint}`} conn={conn} ro={ro} onSaved={() => onSaved(conn)} onOpen={() => onWhere(conn.id)} />
        )}
        {saved && form.id != null && <LatestEvaluations connectionId={form.id} />}
      </div>
    </RightSlidePanel>
  );
}

function Prices({ providers, canEdit }: { providers: Provider[]; canEdit: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: PKEY, queryFn: async () => (await apiClient.get<{ list: Price[]; overrides: Price[] }>('/ai-models/prices')).data });
  const [f, setF] = useState({ provider: 'azure_openai', model: '', input: '', output: '' });
  const [msg, setMsg] = useState<string | null>(null);
  const put = async (b: { provider: string; model: string; input: number | null; output: number | null }) => {
    setMsg(null);
    try { qc.setQueryData(PKEY, (await apiClient.put('/ai-models/prices', b)).data); setF({ ...f, model: '', input: '', output: '' }); }
    catch (e) { setMsg(errText(e)); }
  };
  const label2 = (k: string) => providers.find((p) => p.key === k)?.label ?? k;
  const price = (v: string) => (v.trim() !== '' && Number.isFinite(Number(v)) && Number(v) >= 0 ? Number(v) : null);
  const inP = price(f.input), outP = price(f.output);
  const bad = (v: string) => v.trim() !== '' && price(v) == null;
  const rows = q.data?.overrides ?? [];
  return (
    <Box title="Model prices" sub={`USD per 1M tokens. ${q.data?.list.length ?? 0} list prices are built in, each read from the provider's own pricing page on a stated day; your own prices win, and any model without a price has no cost shown.`} data-ai-prices="">
      <table className={`w-full border-collapse ${DENSE}`}>
        <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
          <th className="ix-thead px-3 py-2">Provider</th><th className="ix-thead px-3 py-2">Model</th>
          <th className="ix-thead px-3 py-2 text-right">Input</th><th className="ix-thead px-3 py-2 text-right">Output</th><th className="ix-thead px-3 py-2" />
        </tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.provider}:${r.model}`} className="border-b border-[#EEF1F4]">
              <td className={TD}>{label2(r.provider)}</td><td className={`${TD} font-mono`} style={{ overflowWrap: 'anywhere' }}>{r.model}</td>
              <td className={`${TD} text-right tabular-nums`}>{r.input}</td><td className={`${TD} text-right tabular-nums`}>{r.output}</td>
              <td className={`${TD} text-right`}>{canEdit && <button type="button" onClick={() => put({ provider: r.provider, model: r.model, input: null, output: null })} className="text-[11.5px] font-semibold text-[#B23A3A] hover:underline">Remove</button>}</td>
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={5} className={`${TD} text-[#94A3B8]`}>No prices of your own yet.</td></tr>}
        </tbody>
      </table>
      {canEdit && (
        <div className="flex flex-wrap items-end gap-2 border-t p-3" style={{ borderColor: T.border }}>
          <select value={f.provider} onChange={(e) => setF({ ...f, provider: e.target.value })} className={input} style={{ borderColor: T.border }} aria-label="Provider">
            {providers.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
          </select>
          <input value={f.model} onChange={(e) => setF({ ...f, model: e.target.value })} placeholder="Model" className={`${input} min-w-[160px] flex-1`} style={{ borderColor: T.border }} aria-label="Model" />
          <input value={f.input} onChange={(e) => setF({ ...f, input: e.target.value })} placeholder="Input" inputMode="decimal" className={`${input} w-20`} style={{ borderColor: bad(f.input) ? T.danger : T.border }} aria-label="Input price, USD per 1M tokens" aria-invalid={bad(f.input)} />
          <input value={f.output} onChange={(e) => setF({ ...f, output: e.target.value })} placeholder="Output" inputMode="decimal" className={`${input} w-20`} style={{ borderColor: bad(f.output) ? T.danger : T.border }} aria-label="Output price, USD per 1M tokens" aria-invalid={bad(f.output)} />
          <button type="button" disabled={!f.model.trim() || inP == null || outP == null} onClick={() => put({ provider: f.provider, model: f.model.trim(), input: inP, output: outP })}
            className={btn} style={{ borderColor: T.base, color: T.base }}>Set price</button>
          {(bad(f.input) || bad(f.output)) && <span className="text-[12px]" style={{ color: T.danger }}>Prices are numbers of 0 or more.</span>}
          {msg && <span className="text-[12px] font-semibold" style={{ color: T.danger }}>{msg}</span>}
        </div>
      )}
    </Box>
  );
}

/** The two ways a bank runs the gateway (owner 2026-12-14): on CAIVA's own key (one built-in account, no key entered,
 *  CAIVA's spend on the AI usage page) or on the bank's own key (an account it adds; its own spend). */
function TwoWays({ caiva, ro, onOwn, onCaiva }: { caiva: Conn | null; ro: boolean; onOwn: () => void; onCaiva: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const useCaiva = async () => {
    setBusy(true); setErr(null);
    try { await apiClient.post('/ai-models/connections/use-caiva'); onCaiva(); }
    catch (e) { setErr(errText(e, 'turn on')); }
    finally { setBusy(false); }
  };
  const card = 'flex min-w-0 flex-1 flex-col gap-2 rounded-lg border bg-white p-3.5';
  const act = 'inline-flex w-fit items-center gap-1.5 rounded-md px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50';
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2" data-gateway-two-ways>
      <div className={card} style={{ borderColor: caiva ? '#1D9E75' : T.border }} data-way="caiva">
        <p className="flex items-center gap-1.5 text-[13.5px] font-semibold text-[#0F172A]"><Sparkles size={15} aria-hidden className="text-[#005B96]" /> Use CAIVA&apos;s AI</p>
        <p className="text-[12.5px]" style={{ color: T.muted }}>No key to enter. Calls run on CAIVA&apos;s own OpenAI key; CAIVA pays and counts them on the <Link href="/admin/ai-usage" className={`font-semibold text-[#005B96] hover:underline ${focusRing}`}>AI usage</Link> page.</p>
        {caiva
          ? <span className="text-[12px] font-semibold text-[#0F6E56]" data-caiva-on>Built in and on: the route &ldquo;caiva-chat&rdquo; uses it. Give staff a key under Keys &amp; access; nothing is spent until a key is used.</span>
          : <button type="button" disabled={ro || busy} onClick={useCaiva} data-action="use-caiva" className={`${act} text-white`} style={{ background: T.base }}>
              <Sparkles size={14} aria-hidden /> {busy ? 'Turning on…' : "Use CAIVA's AI"}</button>}
        {err && <span role="alert" className="text-[12px] font-semibold" style={{ color: T.danger }}>{err}</span>}
      </div>
      <div className={card} style={{ borderColor: T.border }} data-way="own">
        <p className="flex items-center gap-1.5 text-[13.5px] font-semibold text-[#0F172A]"><KeyRound size={15} aria-hidden className="text-[#005B96]" /> Use our own key</p>
        <p className="text-[12.5px]" style={{ color: T.muted }}>Add the bank&apos;s OpenAI, Azure OpenAI, Anthropic or in-house model key. The bank&apos;s account pays; CAIVA keeps its own key for its own features only.</p>
        <button type="button" disabled={ro} onClick={onOwn} data-action="add" className={act} style={{ border: `1px solid ${T.border}`, color: T.base }}>
          <Plus size={14} aria-hidden /> Add our own key</button>
      </div>
    </div>
  );
}

/** The AI gateway's Providers tab: the provider accounts (key + prices) the gateway's routes, LLM evaluations and
 *  bypass detection use. Was Administration → AI model connections; its old links redirect here. */
export function ProvidersTab() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEY, queryFn: async () => (await apiClient.get<ListView>('/ai-models/connections')).data });
  const [fromItem, setFromItem] = useUrlState<string>('from_item', '');
  const [open, setOpen] = useState<Form | null>(null);
  const [itemErr, setItemErr] = useState<string | null>(null);
  const [where, setWhere] = useState<number | null>(null);
  const refreshKeys = useRefreshKeys();
  useEffect(() => {
    if (!fromItem) return;
    apiClient.get<Draft>('/ai-models/connections/from-ai-item', { params: { item_id: fromItem } })
      .then((r) => setOpen(fromDraft(r.data)))
      .catch((e) => setItemErr(errText(e, 'create')))
      .finally(() => setFromItem(null, 'replace'));
  }, [fromItem, setFromItem]);
  const d = q.data;
  if (q.isError) {
    return (
      <p role="alert" className="flex flex-wrap items-center gap-2 p-4 text-[13px]" style={{ color: T.danger }}>{errText(q.error, 'view')}
        <button type="button" onClick={() => q.refetch()} className={btn} style={{ borderColor: T.border, color: T.base }}>Try again</button>
      </p>
    );
  }
  if (!d) {
    return (
      <div className="flex flex-col gap-3 p-1" aria-busy="true" aria-label="Loading the AI provider accounts">
        <div className="h-6 w-64 animate-pulse rounded bg-[#EEF1F5]" />
        {Array.from({ length: 5 }, (_, i) => <div key={i} className="h-9 animate-pulse rounded-md bg-[#F3F5F8]" />)}
      </div>
    );
  }
  const ro = !d.can_edit;
  const refresh = () => { qc.invalidateQueries({ queryKey: KEY }); refreshKeys(); };

  return (
    <div className="flex min-h-0 flex-col" data-ai-models-admin>
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3">
        <div className="flex min-w-0 items-center gap-1">
          <p className="text-[12.5px]" style={{ color: T.muted }}>The AI provider accounts (OpenAI, Azure OpenAI, Anthropic, a model server in the bank…) that the gateway&apos;s routes and LLM evaluations call: their keys and prices.</p>
          <HowThisWorks compact>
            Each connection is one model provider: OpenAI, Azure OpenAI, Anthropic, Google Gemini, Mistral, xAI, or a server
            inside the bank (Ollama, LM Studio, vLLM, Hugging Face TGI and any OpenAI-compatible API).
            <br /><br />
            <b>The key.</b> Stored encrypted and never shown again: only its last four characters. Changing the provider or
            the address needs the key again, so a saved key is never sent to a new address. Every change is in the audit log, without the key.
            <br /><br />
            <b>Addresses.</b> Cloud metadata and link-local addresses are always refused. A private network address needs
            &ldquo;Allow private network&rdquo; on the connection.
            <br /><br />
            <b>Test connection</b> sends one real request for one token. A model server found by AI discovery offers
            &ldquo;Create model connection&rdquo; on its AI item, which opens this form filled in. Of the cloud AI found in your
            accounts, only Azure OpenAI deployments can be connected; Amazon Bedrock, SageMaker and Google Vertex AI are
            inventoried but have no connection type yet.
            <br /><br />
            <b>Two ways.</b> &ldquo;Use CAIVA&apos;s AI&rdquo; runs the gateway on CAIVA&apos;s own OpenAI key: no key to enter,
            CAIVA pays and counts it on the AI usage page. &ldquo;Use our own key&rdquo; runs it on the bank&apos;s key and account.
            CAIVA&apos;s own features (Help Desk, pentest…) always use CAIVA&apos;s key.
          </HowThisWorks>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {itemErr && <span role="status" className="max-w-[420px] text-[12px] font-semibold" style={{ color: T.danger }}>{itemErr}</span>}
        </div>
      </div>
      <div>
        <div className="flex flex-col gap-3 pb-4">
          <TwoWays caiva={d.connections.find((c) => c.source === 'caiva') ?? null} ro={ro}
            onOwn={() => setOpen(blank())} onCaiva={refresh} />
          <Box title={`Connections (${d.connections.length})`} sub={ro ? 'Read only: changing these needs the admin:settings:edit permission.' : undefined} data-ai-connections="">
            <table className={`w-full table-fixed border-collapse ${DENSE}`} data-ai-models-table>
              <colgroup><col style={{ width: '20%' }} /><col style={{ width: '12%' }} /><col style={{ width: '22%' }} /><col style={{ width: '15%' }} /><col style={{ width: '9%' }} /><col style={{ width: '11%' }} /><col style={{ width: 118 }} /></colgroup>
              <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                <th className="ix-thead px-3 py-2">Name</th><th className="ix-thead px-3 py-2">Provider</th><th className="ix-thead px-3 py-2">Address</th>
                <th className="ix-thead px-3 py-2">Models</th><th className="ix-thead px-3 py-2">Key</th><th className="ix-thead px-3 py-2">Source</th><th className="ix-thead px-3 py-2">Where used</th>
              </tr></thead>
              <tbody>
                {d.connections.map((c) => (
                  <tr key={c.id} onClick={() => setOpen(fromConn(c))}
                    className="cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC]" data-ai-model-row={c.id}>
                    <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                      <button type="button" onClick={(e) => { e.stopPropagation(); setOpen(fromConn(c)); }} aria-label={`Open ${c.name}`}
                        className={`cursor-pointer border-0 bg-transparent p-0 text-left font-semibold text-[#0F172A] hover:text-[#005B96] hover:underline ${focusRing}`}>{c.name}</button>
                    </td>
                    <td className={TD}>{c.provider_label}</td>
                    <td className={`${TD} font-mono text-[11.5px]`} style={{ overflowWrap: 'anywhere' }}>{c.base_url}{c.allow_private_network && <span className="ml-1 font-sans text-[10.5px] text-[#9A6410]">private network</span>}</td>
                    <td className={TD} title={c.models.join(', ') || undefined} style={{ overflowWrap: 'anywhere' }}>{c.models.length ? `${c.models.slice(0, 2).join(', ')}${c.models.length > 2 ? ` +${c.models.length - 2}` : ''}` : <span className="text-[#94A3B8]">none declared</span>}</td>
                    <td className={TD}>{c.caiva_key ? "CAIVA's key" : c.api_key_set ? `••••${c.api_key_hint ?? ''}` : <span className="text-[#94A3B8]">none</span>}</td>
                    <td className={TD}>{c.source === 'ai_inventory' && c.ai_item_ref ? (
                      <Link href={`/assets?tab=ai&ai.pick=${encodeURIComponent(c.ai_item_ref)}`} onClick={(e) => e.stopPropagation()}
                        className={`font-semibold text-[#005B96] hover:underline ${focusRing}`} title="Open the AI inventory item it was made from">AI inventory</Link>
                    ) : c.source === 'ai_inventory' ? 'AI inventory' : c.source === 'caiva' ? 'CAIVA (built in)' : 'Added here'}</td>
                    <td className={TD}>{c.source === 'caiva' ? (
                      <Link href="/admin/ai-usage" onClick={(e) => e.stopPropagation()}
                        className={`text-[12px] font-semibold text-[#005B96] hover:underline ${focusRing}`}>AI usage page</Link>
                    ) : <>
                      <button type="button" onClick={(e) => { e.stopPropagation(); setWhere(c.id); }} data-action="where-used"
                        className={`border-0 bg-transparent p-0 text-left text-[12px] font-semibold text-[#005B96] hover:underline ${focusRing}`}>Where it&apos;s used</button>
                      {c.watch_usage && <span className="block text-[10.5px] text-[#64748B]">watching</span>}
                    </>}</td>
                  </tr>
                ))}
                {!d.connections.length && <tr><td colSpan={7} className={`${TD} py-6 text-center text-[#94A3B8]`}>No model connections yet. Add one, or use &ldquo;Create model connection&rdquo; on a model server in Inventory → AI.</td></tr>}
              </tbody>
            </table>
          </Box>
          <Prices providers={d.providers} canEdit={d.can_edit} />
        </div>
      </div>
      {open && <ConnectionForm f={open} conn={d.connections.find((c) => c.id === open.id) ?? null} providers={d.providers} ro={ro}
        onClose={() => setOpen(null)} onSaved={refresh} onWhere={(id) => { setOpen(null); setWhere(id); }} />}
      {where != null && <WhereUsedPanel connId={where} canEdit={d.can_edit} onClose={() => setWhere(null)} />}
    </div>
  );
}
