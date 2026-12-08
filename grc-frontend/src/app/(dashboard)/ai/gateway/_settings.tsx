'use client';

/** Settings tab: prompt and reply capture, personal-data masking, the two retention periods, the fixed alert
 *  and health rules (read-only), and "Connect your app" with the real address and code samples. */
import { useEffect, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Copy } from 'lucide-react';
import apiClient from '@/lib/api';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box } from '../../admin/ai-guardrails/_box';
import { QK, errText, gatewayBaseUrl, getRoutes, getSettings, type Settings, type SettingsBody } from './_api';
import { Failed, Field, Loading, Segmented, input, pct, primary } from './_ui';

function Toggle({ checked, onChange, disabled, title, children }: {
  checked: boolean; onChange: (v: boolean) => void; disabled: boolean; title: string; children: ReactNode;
}) {
  return (
    <label className={`flex items-start gap-3 ${disabled ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
      <input type="checkbox" role="switch" className={`mt-1 h-4 w-4 ${focusRing}`} checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="min-w-0">
        <span className="block text-[13px] font-semibold" style={{ color: T.text }}>{title}</span>
        <span className="block text-[12px]" style={{ color: T.muted }}>{children}</span>
      </span>
    </label>
  );
}

function Days({ label, value, min, max, onChange, disabled, hint }: {
  label: string; value: number; min: number; max: number; onChange: (v: number) => void; disabled: boolean; hint: string;
}) {
  return (
    <label className="flex flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
      {label}
      <span className="flex items-center gap-2 font-normal">
        <input type="number" min={min} max={max} step={1} value={Number.isFinite(value) ? value : ''} disabled={disabled}
          onChange={(e) => onChange(e.target.value === '' ? NaN : Math.round(Number(e.target.value)))}
          className={`${input} ${focusRing} w-[90px]`} style={{ borderColor: value >= min && value <= max ? T.border : T.danger }} />
        <span style={{ color: T.muted }}>days ({min}–{max}). {hint}</span>
      </span>
    </label>
  );
}

function Form({ s }: { s: Settings }) {
  const qc = useQueryClient();
  const pick = (x: Settings): SettingsBody => ({ capture: x.capture, pii_mask: x.pii_mask, retention_days: x.retention_days, payload_retention_days: x.payload_retention_days });
  const [f, setF] = useState<SettingsBody>(pick(s));
  useEffect(() => setF(pick(s)), [s]);
  const save = useMutation({
    mutationFn: async () => (await apiClient.put<Settings>('/ai-gateway/settings', f)).data,
    onSuccess: (x) => qc.setQueryData(QK.settings, x),
  });
  const fx = s.fixed;
  const ok = f.retention_days >= fx.retention_min_days && f.retention_days <= fx.retention_max_days
    && f.payload_retention_days >= fx.payload_retention_min_days && f.payload_retention_days <= fx.payload_retention_max_days;
  const dirty = JSON.stringify(f) !== JSON.stringify(pick(s));
  const ro = !s.can_edit;
  return (
    <Box title="Prompts, replies and retention" sub={ro ? 'Only administrators change these settings.' : undefined}>
      <form className="flex flex-col gap-4 px-4 py-4" onSubmit={(e) => { e.preventDefault(); if (ok && dirty) save.mutate(); }}>
        {save.isError && <Failed message={errText(save.error)} />}
        <Toggle title="Store prompts and replies" checked={f.capture} disabled={ro} onChange={(v) => setF({ ...f, capture: v })}>
          Keeps each call&apos;s messages and reply (up to {fx.payload_cap_kb} KB each) so administrators can inspect it in the request log.
          Secrets such as keys, passwords and tokens are always masked before anything is stored. A key can opt out on its own.
        </Toggle>
        <Toggle title="Also mask personal data" checked={f.pii_mask} disabled={ro || !f.capture} onChange={(v) => setF({ ...f, pii_mask: v })}>
          Names, e-mail addresses, phone and card numbers and national IDs are replaced before storing. On by default for bank tenants.
        </Toggle>
        <div className="grid gap-3 lg:grid-cols-2">
          <Days label="Keep prompts and replies for" value={f.payload_retention_days} min={fx.payload_retention_min_days} max={fx.payload_retention_max_days}
            disabled={ro} onChange={(v) => setF({ ...f, payload_retention_days: v })} hint="Then the text is deleted; the call stays in the log." />
          <Days label="Keep the request log for" value={f.retention_days} min={fx.retention_min_days} max={fx.retention_max_days}
            disabled={ro} onChange={(v) => setF({ ...f, retention_days: v })} hint="Times, tokens, cost and status of each call." />
        </div>
        {!ro && (
          <div className="flex items-center justify-end gap-3">
            {save.isSuccess && !dirty && <span role="status" className="text-[12.5px]" style={{ color: T.success }}>Saved.</span>}
            <button type="submit" className={primary} style={{ background: T.base }} disabled={!ok || !dirty || save.isPending}>Save settings</button>
          </div>
        )}
      </form>
    </Box>
  );
}

function Rules({ s }: { s: Settings }) {
  const fx = s.fixed;
  const h = fx.health;
  return (
    <Box title="Alerts and health rules" sub="Fixed for every tenant.">
      <dl className="grid grid-cols-[200px_1fr] gap-x-4 gap-y-2 px-4 py-3">
        <Field k="Budget alerts">At {fx.budget_alert_thresholds.map((t) => `${t}%`).join(' and ')} of a key&apos;s budget, once per {fx.budget_period}; sent to tenant administrators and the key&apos;s owner.</Field>
        <Field k="Error-spike alert">When a key has at least {fx.error_spike.min_requests} calls on one route and {pct(fx.error_spike.error_rate, 0)} or more of them fail in {fx.error_spike.window_minutes} minutes; at most once an hour per key.</Field>
        <Field k="Route health">Down when none of the last {h.last_calls} calls succeeded; with {h.min_calls}+ calls counted, down at {pct(h.down_error_rate, 0)}+ errors and degraded at {pct(h.degraded_error_rate, 0)}+ errors or p95 above {h.p95_vs_7d_median}× the {h.baseline_days}-day median; fewer calls show as not enough traffic; over the last {h.window_minutes} minutes.</Field>
        <Field k="Guardrails">Calls are checked by the AI guardrails under the feature &quot;Customer AI gateway&quot;, set in Administration → AI guardrails.</Field>
      </dl>
    </Box>
  );
}

function CodeBlock({ code, label }: { code: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <div className="relative">
      <pre className="overflow-x-auto rounded-lg border px-3 py-2.5 font-mono text-[11.5px] leading-relaxed" style={{ borderColor: T.border, background: '#0F172A', color: '#E2E8F0' }} aria-label={label}>{code}</pre>
      <button type="button" className={`absolute right-2 top-2 inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-semibold ${focusRing}`}
        style={{ background: 'rgba(255,255,255,.12)', color: '#fff' }} onClick={async () => { await navigator.clipboard.writeText(code); setDone(true); setTimeout(() => setDone(false), 1500); }}
        aria-label={`Copy the ${label}`}>
        {done ? <Check size={12} aria-hidden /> : <Copy size={12} aria-hidden />}{done ? 'Copied' : 'Copy'}
      </button>
    </div>
  );
}

const LANGS = [{ value: 'curl', label: 'curl' }, { value: 'python', label: 'Python' }, { value: 'js', label: 'JavaScript' }] as const;

function Connect() {
  const routes = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const [lang, setLang] = useState<(typeof LANGS)[number]['value']>('python');
  const [base, setBase] = useState('');
  useEffect(() => setBase(gatewayBaseUrl()), []);
  const model = routes.data?.routes.find((r) => r.enabled)?.name ?? 'your-route-name';
  const code = {
    curl: `curl ${base}/chat/completions \\
  -H "Authorization: Bearer $CAIVA_GATEWAY_KEY" \\
  -H "Content-Type: application/json" \\
  -H "X-User: jane.doe@yourbank.com" \\
  -d '{"model": "${model}", "messages": [{"role": "user", "content": "Hello"}]}'`,
    python: `import os
from openai import OpenAI

client = OpenAI(
    base_url="${base}",
    api_key=os.environ["CAIVA_GATEWAY_KEY"],          # cvk_...
    default_headers={"X-User": "jane.doe@yourbank.com"},  # optional: who asked
)
reply = client.chat.completions.create(
    model="${model}",
    messages=[{"role": "user", "content": "Hello"}],
)
print(reply.choices[0].message.content)`,
    js: `import OpenAI from "openai";

const client = new OpenAI({
  baseURL: "${base}",
  apiKey: process.env.CAIVA_GATEWAY_KEY,              // cvk_...
  defaultHeaders: { "X-User": "jane.doe@yourbank.com" }, // optional: who asked
});
const reply = await client.chat.completions.create({
  model: "${model}",
  messages: [{ role: "user", content: "Hello" }],
});
console.log(reply.choices[0].message.content);`,
  }[lang];
  return (
    <Box title="Connect your app" sub="Any OpenAI-compatible client works: change its address and key, nothing else.">
      <div className="flex flex-col gap-3 px-4 py-3">
        <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-2">
          <Field k="Address (base URL)"><code className="select-all break-all font-mono text-[12px]">{base || '…'}</code></Field>
          <Field k="Key">A gateway key from the Keys tab, sent as <code>Authorization: Bearer cvk_…</code></Field>
          <Field k="Model">A route name from the Routes tab{routes.data?.routes.length ? <>, e.g. <code className="font-mono">{model}</code></> : ''}</Field>
          <Field k="Endpoints"><code>POST /chat/completions</code> (streaming too), <code>POST /embeddings</code>, <code>GET /models</code></Field>
          <Field k="Who asked">Optional <code>X-User</code> header (or the OpenAI <code>user</code> field): shown per request and in &quot;Top users&quot;.</Field>
        </dl>
        <Segmented label="Code sample language" value={lang} options={LANGS} onChange={setLang} />
        <CodeBlock code={code} label={`${LANGS.find((l) => l.value === lang)?.label} sample`} />
      </div>
    </Box>
  );
}

export function SettingsTab() {
  const q = useQuery({ queryKey: QK.settings, queryFn: getSettings });
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the gateway settings" />;
  return (
    <div className="grid gap-3 pb-4 xl:grid-cols-2" data-ai-gateway-settings>
      <div className="flex min-w-0 flex-col gap-3"><Form s={q.data} /><Rules s={q.data} /></div>
      <Connect />
    </div>
  );
}
