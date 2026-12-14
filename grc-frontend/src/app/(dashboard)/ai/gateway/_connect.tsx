'use client';

/** The code to use a gateway key, shown only when a key is made (with that key filled in). The gateway speaks one API, OpenAI's (chat completions,
 *  embeddings, model list); which provider answers (OpenAI, Anthropic, Azure OpenAI, Gemini, a local Ollama / vLLM /
 *  LM Studio server...) is chosen by the route the app names as its model. So every sample here is an OpenAI-style
 *  client pointed at the gateway; apps that only speak another provider's own API are said not to work, not shown. */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Check, Copy } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, gatewayBaseUrl, getRoutes, type Route } from './_api';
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

const LANGS = [
  // one code for every provider (the gateway speaks one API); curl = any other language
  { value: 'python', label: 'Python' }, { value: 'js', label: 'JavaScript' }, { value: 'curl', label: 'Any other language (HTTP)' },
] as const;
type Lang = (typeof LANGS)[number]['value'];

/** What the gateway really forwards; any other field gets a 400 that names it. */
const FORWARDED = 'model, messages, stream (and stream_options), temperature, max_tokens / max_completion_tokens, tools, user, n = 1';

function samples(base: string, model: string, key: string): Record<Lang, string> {
  const all: Record<Lang, string> = {
    curl: `curl ${base}/chat/completions \\
  -H "Authorization: Bearer $CAIVA_GATEWAY_KEY" \\
  -H "Content-Type: application/json" \\
  -H "X-User: user-one" \\
  -d '{"model": "${model}", "messages": [{"role": "user", "content": "Hello"}]}'`,
    python: `# pip install openai
import os
from openai import OpenAI

client = OpenAI(
    base_url="${base}",
    api_key=os.environ["CAIVA_GATEWAY_KEY"],              # cvk_...
    default_headers={"X-User": "user-one"},  # optional: who asked
)
reply = client.chat.completions.create(
    model="${model}",                                     # a model name from the list above
    messages=[{"role": "user", "content": "Hello"}],
)
print(reply.choices[0].message.content)`,
    js: `// npm install openai
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: "${base}",
  apiKey: process.env.CAIVA_GATEWAY_KEY,                // cvk_...
  defaultHeaders: { "X-User": "user-one" }, // optional: who asked
});
const reply = await client.chat.completions.create({
  model: "${model}",                                    // a model name from the list above
  messages: [{ role: "user", content: "Hello" }],
});
console.log(reply.choices[0].message.content);`,
  };
  return Object.fromEntries(Object.entries(all).map(([k, v]) => [k, v.split('cvk_...').join(key)])) as Record<Lang, string>;
}

/** How to use a key just made: the real address, the key (filled in) and route to send, which providers a route can
 *  reach, and samples for curl, the OpenAI SDKs and common tools. */
/** connectionId: the key's account; only that account's models are listed and used in the samples. */
export function Connect({ apiKey, connectionId }: { apiKey?: string; connectionId?: number | null }) {
  const routes = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const [lang, setLang] = useState<Lang>('python');
  const [base, setBase] = useState('');
  useEffect(() => setBase(gatewayBaseUrl()), []);
  const enabled = (routes.data?.routes ?? []).filter((r) => r.enabled && (connectionId == null || r.connection_id === connectionId));
  const model = enabled[0]?.name ?? 'gpt-4o-mini';
  return (
    <div className="flex flex-col gap-3" data-connect-app>
      <div className="rounded-lg border px-3 py-2.5 text-[12.5px] leading-relaxed" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }} data-connect-shape>
        <b style={{ color: T.text }}>One API for every provider.</b> The gateway speaks the OpenAI API (chat completions, embeddings, model list).
        Your app always uses an OpenAI-style client; the <b>model name</b> it sends decides who answers: OpenAI, Anthropic (Claude),
        Azure OpenAI, Google Gemini, Mistral, xAI, or a local server (Ollama, vLLM, LM Studio, Hugging Face TGI). The provider key stays in CAIVA.
      </div>
      <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-2 [&_code]:font-mono [&_code]:text-[11.5px]">
        <Field k="Address (base URL)"><code className="select-all break-all font-mono text-[12px]">{base || '…'}</code></Field>
        <Field k="Key">{apiKey ? 'The key above' : 'Each key'}, sent as <code>Authorization: Bearer cvk_…</code> (never the provider&apos;s own key). The samples read it from <code>CAIVA_GATEWAY_KEY</code></Field>
        <Field k="Model">A model name from the list below{enabled.length ? <>, e.g. <code className="font-mono">{model}</code></> : ''}</Field>
        <Field k="Endpoints"><code>POST /chat/completions</code> (streaming too), <code>POST /embeddings</code>, <code>GET /models</code></Field>
        <Field k="Fields forwarded">{FORWARDED}. Anything else (top_p, stop, response_format&hellip;) is refused with an error naming it.</Field>
        <Field k="Who asked">Optional <code>X-User</code> header (or the OpenAI <code>user</code> field). The calling PC is recorded on its own.</Field>
      </dl>
      {enabled.length > 0 && <RouteList routes={enabled} />}
      <Segmented label="Code sample" value={lang} options={LANGS} onChange={setLang} />
      <CodeBlock code={samples(base, model, apiKey ?? 'cvk_...')[lang]} label={`${LANGS.find((l) => l.value === lang)?.label} sample`} />
      <div className="rounded-lg border px-3 py-2.5 text-[12px] leading-relaxed" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }} data-connect-limits>
        <b>What cannot point at the gateway</b> (it does not speak these APIs): the Anthropic SDK and tools built on it such as Claude Code
        (Anthropic&apos;s Messages API), Google&apos;s Gemini SDK, the <code className="font-mono text-[11.5px]">AzureOpenAI</code> client (deployment URLs), and the OpenAI Responses or
        Assistants APIs. To reach Claude, Gemini or an Azure deployment through CAIVA, use the OpenAI client above with a route to that provider.
      </div>
    </div>
  );
}

/** Which provider and model each route reaches, so the app picks the right route name. */
function RouteList({ routes }: { routes: Route[] }) {
  return (
    <div className="rounded-lg border" style={{ borderColor: T.border }} data-connect-routes>
      <p className="border-b px-3 py-1.5 text-[11px] font-semibold uppercase tracking-[.04em]" style={{ borderColor: T.border, color: T.muted }}>Models you can call (send the name as &ldquo;model&rdquo;)</p>
      <ul className="max-h-40 overflow-y-auto text-[12.5px]">
        {routes.map((r) => (
          <li key={r.id} className="flex items-center gap-2 border-b px-3 py-1 last:border-0" style={{ borderColor: '#EEF1F4' }}>
            <code className="font-mono font-semibold" style={{ color: T.text }}>{r.name}</code>
            <span className="truncate" style={{ color: T.muted }}>→ {r.connection?.provider_label ?? 'no connection'} · {r.model}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
