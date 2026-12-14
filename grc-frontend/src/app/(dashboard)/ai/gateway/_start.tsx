'use client';

/** The gateway's first page: its two ways, each with its steps ticked once done.
 *  A: CAIVA's own AI (built in, CAIVA pays). B: the organization's own provider key (the organization pays). */
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Check, KeyRound, Sparkles } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getKeys, getRoutes, type GatewayKey } from './_api';

type Step = { done: boolean; title: string; text: string; action?: ReactNode };

/** A key that may use one of these routes (no list = every route). */
const keyFor = (keys: GatewayKey[], routes: string[]) => routes.length > 0 &&
  keys.some((k) => k.status === 'active' && (!k.allowed_routes || k.allowed_routes.some((r) => routes.includes(r))));

function Case({ icon, title, sub, steps, data, connect }: {
  icon: ReactNode; title: string; sub: string; steps: Step[]; data: string; connect: ReactNode;
}) {
  const ready = steps.every((s) => s.done);
  return (
    <section className="flex min-w-0 flex-col gap-3 rounded-xl border bg-white p-4" style={{ borderColor: ready ? '#1D9E75' : T.border }} data-gateway-case={data}>
      <div>
        <h2 className="flex items-center gap-2 text-[15px] font-bold" style={{ color: T.text }}>{icon}{title}
          {ready && <span className="rounded-full px-2 py-0.5 text-[11px] font-semibold" style={{ background: '#E7F6EF', color: '#0F6E56' }}>Ready</span>}
        </h2>
        <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>{sub}</p>
      </div>
      <ol className="flex flex-col gap-2">
        {steps.map((s, i) => (
          <li key={s.title} className="flex items-start gap-2.5 rounded-lg border px-3 py-2" style={{ borderColor: s.done ? '#A7F3D0' : T.border, background: s.done ? '#F0FDF4' : '#fff' }}
            data-step-done={s.done || undefined}>
            <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full text-[11px] font-bold"
              style={s.done ? { background: T.success, color: '#fff' } : { background: T.track, color: T.ink2 }}>
              {s.done ? <Check size={12} aria-label="Done" /> : i + 1}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block text-[13px] font-semibold" style={{ color: T.text }}>{s.title}</span>
              <span className="block text-[12px]" style={{ color: T.muted }}>{s.text}</span>
            </span>
            {!s.done && s.action}
          </li>
        ))}
      </ol>
      <div className="mt-auto">{connect}</div>
    </section>
  );
}

export function StartCases({ goProviders, goKeys }: { goProviders: () => void; goKeys: () => void }) {
  const routes = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const keys = useQuery({ queryKey: QK.keys, queryFn: getKeys });
  if (!routes.data || !keys.data) return null;
  const conns = routes.data.connections;
  const caivaIds = conns.filter((c) => c.source === 'caiva').map((c) => c.id);
  const ownIds = conns.filter((c) => c.source !== 'caiva').map((c) => c.id);
  const on = routes.data.routes.filter((r) => r.enabled);
  const caivaRoutes = on.filter((r) => caivaIds.includes(r.connection_id)).map((r) => r.name);
  const ownRoutes = on.filter((r) => ownIds.includes(r.connection_id)).map((r) => r.name);
  const ks = keys.data.keys;
  const btn = (text: string, onClick: () => void) => (
    <button type="button" onClick={onClick} className={`shrink-0 rounded-md border px-2.5 py-1 text-[12px] font-semibold hover:bg-slate-50 ${focusRing}`}
      style={{ borderColor: T.border, color: T.base }}>{text}</button>
  );
  const connect = (
    <p className="m-0 text-[12.5px]" style={{ color: T.muted }}>The code for the app comes with each key, when the key is made.</p>
  );
  return (
    <div className="grid min-w-0 gap-3 lg:grid-cols-2" data-gateway-start>
      <Case data="caiva" icon={<Sparkles size={16} aria-hidden style={{ color: T.base }} />} title="A. Use CAIVA's AI"
        sub="No key to enter. Calls run on CAIVA's own OpenAI account; CAIVA pays. Nothing is spent until a staff key is used."
        connect={connect} steps={[
          { done: caivaIds.length > 0, title: "CAIVA's AI is built in", text: 'Switched on for you, with nothing to set up.' },
          { done: caivaRoutes.length > 0, title: 'Its route "caiva-chat" is on', text: 'The model name your apps send. A key limited to other routes cannot use it.' },
          { done: keyFor(ks, caivaRoutes), title: 'Give staff a key', text: 'One key per app, team or person, with its budget and limits.', action: btn("CAIVA's own model", goKeys) },
        ]} />
      <Case data="own" icon={<KeyRound size={16} aria-hidden style={{ color: T.base }} />} title="B. Use your own key"
        sub="The organization's OpenAI, Azure OpenAI, Anthropic or in-house model key; the organization's account pays. The key stays on the server."
        connect={connect} steps={[
          { done: ownIds.length > 0, title: 'Add your provider key', text: 'Once, under Your own AI account, with the models to use.', action: btn('Add a key', goProviders) },
          { done: ownRoutes.length > 0, title: 'Its models get routes', text: 'Each model you list is made a route: the model name your apps send.',
            action: btn('List a model', goProviders) },
          { done: keyFor(ks, ownRoutes), title: 'Give staff a key', text: 'One key per app, team or person, bound to your account, with its budget and limits.', action: btn('Your own AI account', goProviders) },
        ]} />
    </div>
  );
}
