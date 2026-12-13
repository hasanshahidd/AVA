'use client';

/** "Connect your app": the help panel the page header opens. The real gateway address, which key and route to send,
 *  and copyable curl / Python / JavaScript samples. */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Check, Copy } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, gatewayBaseUrl, getRoutes } from './_api';
import { Field, Segmented } from '@/components/ai/ui';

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

/** The "Connect your app" help: the real address, the key and route to send, and code samples. */
export function Connect() {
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
    <div className="flex flex-col gap-3" data-connect-app>
        <p className="text-[12.5px]" style={{ color: T.ink2 }}>Any OpenAI-compatible client works: change its address and key, nothing else. The provider key stays in CAIVA.</p>
        <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-2">
          <Field k="Address (base URL)"><code className="select-all break-all font-mono text-[12px]">{base || '…'}</code></Field>
          <Field k="Key">A key from the Gateway keys tab, sent as <code>Authorization: Bearer cvk_…</code></Field>
          <Field k="Model">A route name from the Routes tab{routes.data?.routes.length ? <>, e.g. <code className="font-mono">{model}</code></> : ''}</Field>
          <Field k="Endpoints"><code>POST /chat/completions</code> (streaming too), <code>POST /embeddings</code>, <code>GET /models</code></Field>
          <Field k="Who asked">Optional <code>X-User</code> header (or the OpenAI <code>user</code> field): shown per request and when grouping by user. The calling PC is recorded on its own.</Field>
        </dl>
        <Segmented label="Code sample language" value={lang} options={LANGS} onChange={setLang} />
        <CodeBlock code={code} label={`${LANGS.find((l) => l.value === lang)?.label} sample`} />
    </div>
  );
}
