'use client';

/** Administration > AI provider (r16): the tenant's AI service (provider, model, API key) that every Help Desk AI
 *  feature uses (GET/PUT/DELETE /admin/ai-provider, POST /admin/ai-provider/test). The key never comes back from
 *  the server: only its last four characters; a blank key field keeps the saved key. */
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Bot, PlugZap } from 'lucide-react';
import apiClient from '@/lib/api';
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { Box } from '../ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';

type Saved = {
  provider: string; model: string; base_url: string | null; api_version: string | null; api_key_set: boolean;
  api_key_hint: string | null; mask_ip_addresses: boolean; allow_http: boolean; updated_by: string | null; updated_at: string | null;
};
type View = {
  providers: { key: string; label: string }[]; saved: Saved | null; source: 'tenant' | 'server';
  server_configured: boolean; configured: boolean; error: string | null; can_edit: boolean;
};
type Form = { provider: string; model: string; base_url: string; api_version: string; api_key: string; mask_ip_addresses: boolean; allow_http: boolean };
type TestResult = { ok: boolean; message: string; model: string | null; latency_ms: number | null };

const KEY = ['admin', 'ai-provider'];
const load = async () => (await apiClient.get<View>('/admin/ai-provider')).data;
const toForm = (s: Saved | null): Form => ({
  provider: s?.provider ?? 'openai', model: s?.model ?? '', base_url: s?.base_url ?? '', api_version: s?.api_version ?? '',
  api_key: '', mask_ip_addresses: !!s?.mask_ip_addresses, allow_http: !!s?.allow_http,
});
const body = (f: Form) => ({
  provider: f.provider, model: f.model.trim(), base_url: f.provider === 'openai' ? null : f.base_url.trim() || null,
  api_version: f.provider === 'azure_openai' ? f.api_version.trim() || null : null, api_key: f.api_key.trim() || null,
  mask_ip_addresses: f.mask_ip_addresses, allow_http: f.provider === 'openai_compatible' && f.allow_http,
});
const errText = (e: unknown) => {
  const r = (e as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  if (r?.status === 403) return 'You need Administration rights to change the AI provider.';
  return typeof r?.data?.detail === 'string' ? r.data.detail : 'Could not save. Please try again.';
};
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : '');

export default function AiProviderPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEY, queryFn: load });
  const [form, setForm] = useState<Form | null>(null);
  const [busy, setBusy] = useState<'' | 'save' | 'test' | 'reset'>('');
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  useEffect(() => { if (q.data && !form) setForm(toForm(q.data.saved)); }, [q.data, form]);
  const d = q.data;
  const dirty = useMemo(() => !!d && !!form && JSON.stringify(body(form)) !== JSON.stringify(body(toForm(d.saved))), [d, form]);

  if (q.isError) return <p className="p-4 text-[13px]" style={{ color: T.danger }}>{errText(q.error) || 'Could not load the AI provider.'}</p>;
  if (!d || !form) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Loading the AI provider…</p>;

  const done = (v: View, text: string) => { qc.setQueryData(KEY, v); setForm(toForm(v.saved)); setMsg({ ok: true, text }); setTest(null); };
  const save = async () => {
    setBusy('save'); setMsg(null);
    try { done((await apiClient.put<View>('/admin/ai-provider', body(form))).data, 'Saved.'); }
    catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(''); }
  };
  const reset = async () => {
    if (!confirmReset) { setConfirmReset(true); return; }
    setBusy('reset'); setMsg(null);
    try { done((await apiClient.delete<View>('/admin/ai-provider')).data, 'Now using the server default.'); }
    catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(''); setConfirmReset(false); }
  };
  const runTest = async () => {
    setBusy('test'); setTest(null);
    try {
      // what is entered (a blank key uses the saved one); with nothing entered, what the AI uses now
      const sent = form.model.trim() ? body(form) : undefined;
      setTest((await apiClient.post<TestResult>('/admin/ai-provider/test', sent)).data);
    } catch (e) { setTest({ ok: false, message: errText(e), model: null, latency_ms: null }); } finally { setBusy(''); }
  };
  const set = (patch: Partial<Form>) => { setForm({ ...form, ...patch }); setMsg(null); };

  const ro = !d.can_edit;
  const s = d.saved;
  const sameService = !!s && s.provider === form.provider && (form.provider === 'openai' || (s.base_url ?? '') === form.base_url.trim().replace(/\/+$/, ''));
  const keyHint = sameService && s?.api_key_set ? `Saved key ••••${s.api_key_hint ?? ''}: leave blank to keep it` : 'Paste the API key';
  const label = 'flex flex-col gap-1 text-[12px] font-semibold';
  const input = 'rounded-md border px-2.5 py-1.5 text-[13px] font-normal disabled:cursor-not-allowed disabled:bg-[#F6F7FB]';
  const btn = 'rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50';
  const using = d.error ? { text: 'AI is off: the saved settings cannot be read', c: T.danger }
    : d.source === 'tenant' ? { text: 'Using the key saved here', c: T.success }
    : d.server_configured ? { text: 'Using the server default', c: T.base } : { text: 'No AI connected', c: T.warning };

  return (
    <div className="flex min-h-0 flex-col" data-ai-provider-admin>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="flex min-w-0 items-start gap-1">
          <div className="min-w-0">
            <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
              <Bot size={20} style={{ color: T.base }} aria-hidden /> AI provider
            </h1>
            <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>The AI service, model and API key used by the Help Desk AI features.</p>
          </div>
          <HowThisWorks compact>
            Every Help Desk AI feature (form suggestions, ticket categories, knowledge base, change risk, root cause analysis
            and incident reports) uses the service set here. With nothing saved, the server&apos;s own AI configuration is used.
            <br /><br />
            <b>Providers.</b> OpenAI, an Azure OpenAI resource (the model is the deployment name), or any server that speaks
            OpenAI&apos;s chat completions API at the address you give, such as vLLM or Ollama inside the bank. Anthropic and
            other services work only through such an OpenAI-compatible address.
            <br /><br />
            <b>The key.</b> It is stored encrypted and never shown again: only its last four characters. Leave the field blank
            to keep it. Changing the provider or the address needs the key again. Every change is in the audit log, without the key.
            <br /><br />
            <b>Test connection</b> sends one tiny request (&ldquo;Reply with the word OK&rdquo;) with what is entered, without saving it.
          </HowThisWorks>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {msg && <span role="status" data-save-msg={msg.ok ? 'ok' : 'error'} className="max-w-[420px] text-[12px] font-semibold" style={{ color: msg.ok ? T.success : T.danger }}>{msg.text}</span>}
          <button type="button" disabled={!dirty || !!busy} onClick={() => { setForm(toForm(s)); setMsg(null); }} data-action="cancel"
            className={btn} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
          <button type="button" disabled={ro || !dirty || !!busy} onClick={save} data-action="save"
            className="rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50" style={{ background: T.base }}>
            {busy === 'save' ? 'Saving…' : 'Save'}
          </button>
        </div>
      </div>
      <OneWindow className="pr-1">
        <div className="grid grid-cols-1 items-start gap-3 pb-4 lg:grid-cols-[minmax(0,1fr)_minmax(320px,420px)]">
          <Box title="Connection" sub={ro ? 'Read only: changing this needs the admin:settings:edit permission.' : undefined} data-ai-connection="">
            <div className="grid grid-cols-1 gap-3 p-4 md:grid-cols-2" style={{ color: T.ink2 }}>
              <label className={label}>Provider
                <select value={form.provider} disabled={ro} onChange={(e) => set({ provider: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }} data-field="provider">
                  {d.providers.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
                </select>
              </label>
              <label className={label}>{form.provider === 'azure_openai' ? 'Deployment name' : 'Model'}
                <input value={form.model} disabled={ro} onChange={(e) => set({ model: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }}
                  placeholder={form.provider === 'azure_openai' ? 'gpt-4o-prod' : 'gpt-4o-mini'} data-field="model" autoComplete="off" />
              </label>
              {form.provider !== 'openai' && (
                <label className={`${label} md:col-span-2`}>{form.provider === 'azure_openai' ? 'Endpoint' : 'Base URL'}
                  <input value={form.base_url} disabled={ro} onChange={(e) => set({ base_url: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }}
                    placeholder={form.provider === 'azure_openai' ? 'https://my-resource.openai.azure.com' : 'https://llm.bank.internal/v1'} data-field="base_url" autoComplete="off" />
                </label>
              )}
              {form.provider === 'azure_openai' && (
                <label className={label}>API version
                  <input value={form.api_version} disabled={ro} onChange={(e) => set({ api_version: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }}
                    placeholder="2024-10-21" data-field="api_version" autoComplete="off" />
                </label>
              )}
              <label className={`${label} ${form.provider === 'azure_openai' ? '' : 'md:col-span-2'}`}>API key
                <input type="password" value={form.api_key} disabled={ro} onChange={(e) => set({ api_key: e.target.value })} className={input} style={{ borderColor: T.border, color: T.text }}
                  placeholder={form.provider === 'openai_compatible' && !(sameService && s?.api_key_set) ? 'Optional for a server that takes no key' : keyHint}
                  data-field="api_key" autoComplete="new-password" spellCheck={false} />
              </label>
              <div className="flex flex-wrap gap-x-6 gap-y-2 md:col-span-2 text-[12.5px]">
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={form.mask_ip_addresses} disabled={ro} onChange={(e) => set({ mask_ip_addresses: e.target.checked })} data-field="mask_ip_addresses" />
                  Mask IP addresses before they are sent
                </label>
                {form.provider === 'openai_compatible' && form.base_url.trim().startsWith('http://') && (
                  <label className="flex items-center gap-2" style={{ color: T.warning }}>
                    <input type="checkbox" checked={form.allow_http} disabled={ro} onChange={(e) => set({ allow_http: e.target.checked })} data-field="allow_http" />
                    Allow plain http (the key and the data cross the network unencrypted)
                  </label>
                )}
              </div>
            </div>
          </Box>

          <Box title="Status" data-ai-status="">
            <div className="flex flex-col gap-3 p-4 text-[12.5px]" style={{ color: T.ink2 }}>
              <div className="flex items-center gap-2 font-semibold" data-ai-source={d.source}>
                <span className="h-2.5 w-2.5 rounded-full" style={{ background: using.c }} aria-hidden />
                <span style={{ color: using.c }}>{using.text}</span>
              </div>
              {d.error && <p style={{ color: T.danger }}>{d.error}</p>}
              {s && (
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
                  <dt style={{ color: T.muted }}>Provider</dt><dd>{d.providers.find((p) => p.key === s.provider)?.label ?? s.provider}</dd>
                  <dt style={{ color: T.muted }}>Model</dt><dd className="truncate">{s.model}</dd>
                  <dt style={{ color: T.muted }}>API key</dt><dd>{s.api_key_set ? `••••${s.api_key_hint ?? ''}` : 'None'}</dd>
                  {s.updated_at && <><dt style={{ color: T.muted }}>Changed</dt><dd className="truncate">{when(s.updated_at)}{s.updated_by ? ` by ${s.updated_by}` : ''}</dd></>}
                </dl>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" onClick={runTest} disabled={ro || !!busy} data-action="test"
                  className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.base, color: T.base }}>
                  <PlugZap size={14} aria-hidden /> {busy === 'test' ? 'Testing…' : 'Test connection'}
                </button>
                {d.source === 'tenant' && (
                  <button type="button" onClick={reset} disabled={ro || !!busy} data-action="use-server-default"
                    className={btn} style={{ borderColor: confirmReset ? T.danger : T.border, color: confirmReset ? T.danger : T.ink2 }}>
                    {confirmReset ? 'Click again to forget the saved key' : 'Use the server default'}
                  </button>
                )}
              </div>
              {test && (
                <p role="status" data-test-result={test.ok ? 'ok' : 'error'} className="rounded-md border px-3 py-2"
                  style={{ borderColor: test.ok ? '#A7F3D0' : '#FECACA', background: test.ok ? '#ECFDF5' : '#FEF2F2', color: test.ok ? T.success : T.danger }}>
                  <b>{test.ok ? 'OK' : 'Failed'}</b>{test.model ? ` (${test.model})` : ''}: {test.message}
                </p>
              )}
            </div>
          </Box>
        </div>
      </OneWindow>
    </div>
  );
}
