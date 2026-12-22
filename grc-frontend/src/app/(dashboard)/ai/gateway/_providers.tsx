'use client';

/** AI gateway > "Your own AI account" (plan §8.21, was Administration > AI model connections): the
 *  organization's own AI provider accounts that LLM evaluations and the AI gateway call (/ai-models/connections;
 *  Test = one real 1-token request), each with the CAIVA keys bound to it (owner 2026-12-14: a key uses one account;
 *  its calls only ever go to that account, billed by the provider to the organization, never CAIVA's usage). CAIVA's
 *  own model is not listed here: it has its own tab. Saving a connection
 *  makes one gateway route per model (server side), so each row lists the names apps send. Keys never come back from
 *  the server: only their last four characters; a blank key keeps the saved one. ?from_item={host_id}:{key} opens the
 *  form prefilled from an AI inventory item (the "Create model connection" button on the AI item panel). */
import { Fragment, useEffect, useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, PlugZap } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing, T } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { confirmDialog } from '../../helpdesk/_confirm';
import { KeyWatch, WhereUsedPanel, useRefreshKeys } from './_key_usage';
import { AccountKeys, KeyPanel, firstKeyFor, type KeyPanelState } from './_keys';
import { QK, getKeys, getRoutes, type Route } from './_api';
import { FailoverEditor } from './_failover';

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

const KEY = ['ai-models', 'connections'];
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

/** The names apps send as "model": a saved route of this connection for the model, else the model id (what a new
 *  route is named unless another route has that name, then "<connection>-<model>"). */
type Price = { provider: string; model: string; input: number; output: number };
const PRICES_KEY = ['ai-models', 'prices'];
const usd = (n: number) => `$${n.toFixed(2)}`;

/** The provider's models to tick (CAIVA's dated price list, with each price), and a price box for a model typed by
 *  hand that has no price, so the cost of its calls is known (owner 2026-12-14: prices belong in this form). */
function ModelPicker({ provider, models, onChange, ro, addLabel }: { provider: string; models: string[]; onChange: (m: string[]) => void; ro: boolean; addLabel: string }) {
  const [add, setAdd] = useState('');
  const qc = useQueryClient();
  const q = useQuery({ queryKey: PRICES_KEY, queryFn: async () => (await apiClient.get<{ list: Price[]; overrides: Price[] }>('/ai-models/prices')).data });
  const [draft, setDraft] = useState<Record<string, { input: string; output: string }>>({});
  const [err, setErr] = useState<string | null>(null);
  const priced = new Map<string, Price>();
  for (const r of [...(q.data?.list ?? []), ...(q.data?.overrides ?? [])]) if (r.provider === provider) priced.set(r.model, r);
  const listed = (q.data?.list ?? []).filter((r) => r.provider === provider).map((r) => r.model);
  const added = models.filter((m) => !listed.includes(m));
  const addOne = () => { const m = add.trim(); if (m && !models.includes(m)) onChange([...models, m]); setAdd(''); };
  const toggle = (m: string) => onChange(models.includes(m) ? models.filter((x) => x !== m) : [...models, m]);
  const own = new Set((q.data?.overrides ?? []).filter((r) => r.provider === provider).map((r) => r.model));
  const current = (m: string) => {
    const pr = priced.get(m);
    return pr ? { input: String(pr.input), output: String(pr.output) } : { input: '', output: '' };
  };
  const savePrice = async (model: string) => {
    const d = draft[model] ?? current(model);
    setErr(null);
    try {
      qc.setQueryData(PRICES_KEY, (await apiClient.put('/ai-models/prices', { provider, model, input: Number(d.input), output: Number(d.output) })).data);
    } catch {
      setErr(`Could not save the price of ${model}.`);
    }
  };
  return (
    <div className="flex flex-col gap-2" data-model-picker>
      {listed.length > 0 && (
        <fieldset className="grid grid-cols-1 gap-1 rounded-md border px-3 py-2 sm:grid-cols-2" style={{ borderColor: T.border }}>
          <legend className="px-1 text-[11px]" style={{ color: T.muted }}>Tick the models apps may use (price in / out, USD per 1M tokens)</legend>
          {listed.map((m) => {
            const pr = priced.get(m);
            return (
              <label key={m} className="flex items-center gap-2 text-[12.5px] font-normal" style={{ color: T.text }}>
                <input type="checkbox" checked={models.includes(m)} disabled={ro} onChange={() => toggle(m)} data-model={m} />
                <code className="font-mono">{m}</code>
                {pr && <span className="text-[11px] tabular-nums" style={{ color: T.muted }}>{usd(pr.input)} / {usd(pr.output)}</span>}
              </label>
            );
          })}
        </fieldset>
      )}
      <div className="flex flex-col gap-1" data-add-model>
        <span className="text-[11px] font-semibold" style={{ color: T.ink2 }}>{addLabel}</span>
        <div className="flex gap-2">
          <input value={add} disabled={ro} onChange={(e) => setAdd(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addOne(); } }}
            placeholder="Model name, e.g. a new or in-house model" aria-label={addLabel} className={`h-8 flex-1 rounded-md border px-2 font-mono text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }} />
          <button type="button" disabled={ro || !add.trim()} onClick={addOne} className={btn} style={{ borderColor: T.border, color: T.base }}>Add</button>
        </div>
        {added.length > 0 && (
          <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0">
            {added.map((m) => (
              <li key={m} className="flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[12px]" style={{ borderColor: T.border, color: T.text }}>
                {m}
                {!ro && <button type="button" onClick={() => toggle(m)} aria-label={`Remove ${m}`} className="px-0.5" style={{ color: T.muted }}>×</button>}
              </li>
            ))}
          </ul>
        )}
      </div>
      {q.data && models.length > 0 && <span className="text-[11px] font-semibold" style={{ color: T.ink2 }}>Price of each model (USD per 1M tokens), used for the cost of its calls</span>}
      {q.data && models.map((m) => {
        const now = current(m);
        const d = draft[m] ?? now;
        const ok = d.input !== '' && d.output !== '' && Number(d.input) >= 0 && Number(d.output) >= 0;
        const changed = d.input !== now.input || d.output !== now.output;
        const note = !priced.has(m) ? 'no price yet: its calls count as $0' : own.has(m) ? 'your price' : 'the provider\'s list price';
        return (
          <div key={m} className="flex flex-wrap items-center gap-2 text-[12px]" style={{ color: T.ink2 }} data-price-row={m}>
            <code className="min-w-[9rem] font-mono" style={{ color: T.text }}>{m}</code> in
            <input type="number" min={0} step="any" value={d.input} disabled={ro} aria-label={`${m} input price`}
              onChange={(e) => setDraft({ ...draft, [m]: { ...d, input: e.target.value } })} className={`h-7 w-20 rounded-md border px-2 ${focusRing}`} style={{ borderColor: T.border }} />
            out
            <input type="number" min={0} step="any" value={d.output} disabled={ro} aria-label={`${m} output price`}
              onChange={(e) => setDraft({ ...draft, [m]: { ...d, output: e.target.value } })} className={`h-7 w-20 rounded-md border px-2 ${focusRing}`} style={{ borderColor: T.border }} />
            <span className="text-[11px]" style={{ color: priced.has(m) ? T.muted : T.warning }}>{note}</span>
            {changed && <button type="button" disabled={ro || !ok} onClick={() => savePrice(m)} className={`${btn} !py-0.5`} style={{ borderColor: T.border, color: T.base }}>Save price</button>}
          </div>
        );
      })}
      {err && <p role="alert" className="m-0 text-[12px]" style={{ color: T.danger }}>{err}</p>}
    </div>
  );
}

function CallNames({ models, routes }: { models: string[]; routes: Route[] }) {
  const named = models.map((m) => routes.find((r) => r.model === m)?.name ?? m);
  const extra = routes.filter((r) => !models.includes(r.model)).map((r) => r.name);
  const all = [...named, ...extra.filter((n) => !named.includes(n))];
  if (!all.length) return null;
  return (
    <p className="rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: T.border, background: '#F7FAFC', color: T.ink2 }} data-call-names>
      Apps will call these models by name: {all.map((n, i) => <span key={n}>{i ? ', ' : ''}<code className="font-mono" style={{ color: T.text }}>{n}</code></span>)}.
      <span className="block text-[11px]" style={{ color: T.muted }}>Apps reach them with a key of this account; the provider key itself stays in CAIVA.</span>
    </p>
  );
}

function ConnectionForm({ f, conn, providers, routes, ro, onClose, onSaved, onWhere, onKey }: {
  f: Form; conn: Conn | null; providers: Provider[]; routes: Route[]; ro: boolean; onClose: () => void; onSaved: (c: Conn | null) => void; onWhere: (id: number) => void;
  onKey?: (connectionId: number, key: string) => void;   // a new account: saved, then its first key shown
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
      if (!saved && onKey) {
        try { onKey(c.id, await firstKeyFor(c.id, c.name)); }
        catch (e) { setMsg(`Saved, but the key could not be made: ${errText(e)}. Use "Get a key" under the account.`); }
      }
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
      message: `The connection, its saved key${mine.length ? ` and its routes (${mine.map((r) => r.name).join(', ')})` : ''} are removed from CAIVA. Apps that send those names get "model not found".` });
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
  const mine = form.id == null ? [] : routes.filter((r) => r.connection_id === form.id);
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
              {busy === 'save' ? 'Saving…' : !saved && onKey ? 'Save and get key' : 'Save'}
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
        <div className={label}>
          <ModelPicker provider={form.provider} models={body(form).models} ro={ro} onChange={(m) => set({ models: m.join('\n') })}
            addLabel={form.provider === 'azure_openai' ? 'Add a deployment name' : 'Add a model not in the list'} />
          <CallNames models={body(form).models} routes={mine} />
          {saved && form.provider !== 'azure_openai' && (
            <button type="button" onClick={listModels} disabled={ro || !!busy} className={`${btn} self-start`} style={{ borderColor: T.border, color: T.base }} data-action="list-models">
              {busy === 'list' ? 'Listing…' : 'Fill from the service'}
            </button>
          )}
        </div>
        <label className="flex items-start gap-2 text-[12.5px]">
          <input type="checkbox" checked={form.allow_private_network} disabled={ro} onChange={(e) => set({ allow_private_network: e.target.checked })} data-field="allow_private_network" className="mt-0.5" />
          <span>Allow private network addresses (a model server on the LAN, such as Ollama or LM Studio). Cloud metadata and link-local addresses are always refused.</span>
        </label>
        {msg && <p role="status" className="text-[12px] font-semibold" style={{ color: msg === 'Saved.' ? T.success : T.danger }}>{msg}</p>}
        {saved && form.id != null && <FailoverEditor connectionId={form.id} />}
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

/** The AI gateway's "Your own AI account" tab: the organization's own provider accounts (key + prices) the
 *  gateway's routes, LLM evaluations and bypass detection use, each with its CAIVA keys and a button for a new one
 *  (the key form opens here, bound to that account). Was Administration → AI model connections; its old links
 *  redirect here. */
export function ProvidersTab({ openRequests }: { openRequests?: (f: Record<string, string>) => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEY, queryFn: async () => (await apiClient.get<ListView>('/ai-models/connections')).data });
  const rq = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const kq = useQuery({ queryKey: QK.keys, queryFn: getKeys });
  const [keyPanel, setKeyPanel] = useState<KeyPanelState>(null);
  const routes = rq.data?.routes ?? [];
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
  const own = d.connections.filter((c) => c.source !== 'caiva');   // CAIVA's own model has its own tab
  const keysOf = (id: number) => (kq.data?.keys ?? []).filter((k) => k.connection_id === id && k.account_kind === 'own');
  const refresh = () => { qc.invalidateQueries({ queryKey: KEY }); qc.invalidateQueries({ queryKey: ['ai-gateway'] }); refreshKeys(); };
  const removeConn = async (c: Conn) => {
    const names = routes.filter((r) => r.connection_id === c.id).map((r) => r.name);
    const ok = await confirmDialog({ title: `Delete "${c.name}"?`, danger: true, confirmLabel: 'Delete connection',
      message: `The connection${c.api_key_set ? ', its saved key' : ''}${names.length ? ` and its model names (${names.join(', ')})` : ''} are removed from CAIVA. Apps that send those names get "model not found".` });
    if (!ok) return;
    try { await apiClient.delete(`/ai-models/connections/${c.id}`); refresh(); }
    catch (e) { window.alert(errText(e, 'delete')); }
  };

  return (
    <div className="flex min-h-0 flex-col" data-ai-models-admin>
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3">
        <div className="flex min-w-0 items-center gap-1">
          <p className="text-[12.5px]" style={{ color: T.muted }}>Your organization&apos;s own AI accounts (OpenAI, Azure OpenAI, Anthropic, a model server in the organization…), with your own key. Each gets its own CAIVA keys: their calls only ever go to that account, are billed by your provider to you, and are not part of CAIVA&apos;s AI usage.</p>
          <HowThisWorks compact>
            Each connection is one model provider: OpenAI, Azure OpenAI, Anthropic, Google Gemini, Mistral, xAI, or a server
            inside the organization (Ollama, LM Studio, vLLM, Hugging Face TGI and any OpenAI-compatible API).
            <br /><br />
            <b>Model names.</b> Each model you tick becomes a name apps can send as &ldquo;model&rdquo; with their gateway key
            (the model id, or &ldquo;connection-model&rdquo; when another account already uses that name). A key can be limited to
            some models in its form.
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
            <b>Two ways, one account per key.</b> CAIVA&apos;s own model (the other tab) runs on CAIVA&apos;s key: CAIVA pays and
            counts it on the AI usage page. An account here runs on your own key: each CAIVA key made for it reaches only
            that account, and its tokens and cost are yours (AI usage → Your own AI accounts), never CAIVA&apos;s.
            CAIVA&apos;s own features (Help Desk, pentest…) always use CAIVA&apos;s key.
          </HowThisWorks>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {itemErr && <span role="status" className="max-w-[420px] text-[12px] font-semibold" style={{ color: T.danger }}>{itemErr}</span>}
        </div>
      </div>
      <div>
        <div className="flex flex-col gap-3 pb-4">
          <Box title={`Your own AI accounts (${own.length})`} sub={ro ? 'Read only: changing these needs the admin:settings:edit permission.' : undefined} data-ai-connections=""
            right={!ro && (
              <button type="button" onClick={() => setOpen(blank())} data-action="add"
                className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-[12.5px] font-semibold text-white ${focusRing}`} style={{ background: T.base }}>
                <Plus size={14} aria-hidden /> Add your own key
              </button>
            )}>
            <table className={`w-full table-fixed border-collapse ${DENSE}`} data-ai-models-table>
              <colgroup><col style={{ width: '18%' }} /><col style={{ width: '9%' }} /><col style={{ width: '20%' }} /><col style={{ width: '14%' }} /><col style={{ width: '8%' }} /><col style={{ width: '10%' }} /><col style={{ width: 118 }} />{!ro && <col style={{ width: 148 }} />}</colgroup>
              <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                <th className="ix-thead px-3 py-2">Name</th><th className="ix-thead px-3 py-2">Provider</th><th className="ix-thead px-3 py-2">Address</th>
                <th className="ix-thead px-3 py-2">Model names apps send</th><th className="ix-thead px-3 py-2">Key</th><th className="ix-thead px-3 py-2">Source</th><th className="ix-thead px-3 py-2">Where used</th>{!ro && <th className="ix-thead px-3 py-2"><span className="sr-only">Actions</span></th>}
              </tr></thead>
              <tbody>
                {own.map((c) => (
                  <Fragment key={c.id}>
                  <tr onClick={() => setOpen(fromConn(c))}
                    className="cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC]" data-ai-model-row={c.id}>
                    <td className={TD} style={{ overflowWrap: 'anywhere' }}>
                      <button type="button" onClick={(e) => { e.stopPropagation(); setOpen(fromConn(c)); }} aria-label={`Open ${c.name}`}
                        className={`cursor-pointer border-0 bg-transparent p-0 text-left font-semibold text-[#0F172A] hover:text-[#005B96] hover:underline ${focusRing}`}>{c.source === 'caiva' ? "CAIVA's own model" : c.name}</button>
                      {c.source === 'caiva' && <span className="block text-[11px] font-normal text-[#64748B]">no key of yours needed</span>}
                    </td>
                    <td className={TD}>{c.provider_label}</td>
                    <td className={`${TD} font-mono text-[11.5px]`} style={{ overflowWrap: 'anywhere' }}>{c.base_url}{c.allow_private_network && <span className="ml-1 font-sans text-[10.5px] text-[#9A6410]">private network</span>}</td>
                    {(() => {
                      const rs = routes.filter((r) => r.connection_id === c.id);
                      return (
                        <td className={TD} title={rs.map((r) => `${r.name} → ${r.model}${r.enabled ? '' : ' (off)'}`).join('\n') || undefined} style={{ overflowWrap: 'anywhere' }} data-conn-routes>
                          {rs.length ? <span className="font-mono text-[11.5px]">{rs.slice(0, 3).map((r) => r.name).join(', ')}{rs.length > 3 ? ` +${rs.length - 3}` : ''}</span>
                            : <span className="text-[#94A3B8]">{c.models.length ? 'none yet: open and press Save' : 'no models ticked'}</span>}
                        </td>
                      );
                    })()}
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
                    {!ro && (
                      <td className={`${TD} whitespace-nowrap`} onClick={(e) => e.stopPropagation()}>
                        <button type="button" onClick={() => setOpen(fromConn(c))} className={btn} style={{ borderColor: T.base, color: T.base }}>Edit</button>
                        {c.source !== 'caiva' && (
                          <button type="button" onClick={() => removeConn(c)} data-action="row-delete" className={`${btn} ml-1.5`}
                            style={{ borderColor: T.border, color: T.danger }}>Delete</button>
                        )}
                      </td>
                    )}
                  </tr>
                  <tr className="border-b border-[#E2E8F0]" data-account-keys-row={c.id}>
                    <td colSpan={ro ? 7 : 8} className="px-3 pb-3 pt-1" style={{ background: '#FBFCFD' }}>
                      <AccountKeys keys={keysOf(c.id)} canEdit={!ro && !!kq.data?.can_edit} openRequests={openRequests}
                        onNew={() => setKeyPanel({ mode: 'new', connectionId: c.id })} onEdit={(k) => setKeyPanel({ mode: 'edit', key: k })} />
                    </td>
                  </tr>
                  </Fragment>
                ))}
                {!own.length && <tr><td colSpan={ro ? 7 : 8} className={`${TD} py-6 text-center text-[#94A3B8]`}>No AI account of your own yet. Add one with your own key, or use &ldquo;Create model connection&rdquo; on a model server in Inventory → AI. CAIVA&apos;s own model needs none: see its tab.</td></tr>}
              </tbody>
            </table>
          </Box>
        </div>
      </div>
      {open && <ConnectionForm f={open} conn={d.connections.find((c) => c.id === open.id) ?? null} providers={d.providers} routes={routes} ro={ro}
        onClose={() => setOpen(null)} onSaved={refresh} onWhere={(id) => { setOpen(null); setWhere(id); }}
        onKey={(connectionId, value) => { setOpen(null); kq.refetch(); setKeyPanel({ mode: 'created', value, connectionId }); }} />}
      <KeyPanel panel={keyPanel} setPanel={setKeyPanel} />
      {where != null && <WhereUsedPanel connId={where} canEdit={d.can_edit} onClose={() => setWhere(null)} />}
    </div>
  );
}
