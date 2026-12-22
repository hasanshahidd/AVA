'use client';

/** "If it fails, try" (gap 7): each model (route) of an account can list backup models, tried in order when it
 *  cannot be reached, times out, has a server error or is rate limited, before anything is sent to the app. Only the
 *  same side is offered (CAIVA's own model backs up CAIVA's own model; your own accounts back up your own accounts);
 *  the server refuses anything else and checks it again on every call. Plus the "Failed over" badge of the log. */
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowUp, X } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { btn, errText } from '@/components/ai/ui';
import { QK, getRoutes, putFallbacks, type Balance, type Connection, type Fallback, type Route } from './_api';

const SPREAD: { value: Balance; label: string }[] = [
  { value: 'off', label: 'Off: always this model first' },
  { value: 'even', label: 'Evenly: take turns' },
  { value: 'fastest', label: 'Fastest first' },
];

export function FailedOver({ n }: { n: number }) {
  return (
    <span className="shrink-0 rounded px-1.5 py-0.5 text-[10.5px] font-semibold" style={{ background: '#FEF4E4', color: T.warning }}
      title={`${n} model${n === 1 ? '' : 's'} failed first; a backup from "If it fails, try" was used`} data-failed-over={n}>
      Failed over
    </span>
  );
}

const same = (a: Fallback, b: Fallback) => a.connection_id === b.connection_id && a.model === b.model;

function RouteBackups({ route, routes, conns, canEdit }: { route: Route; routes: Route[]; conns: Connection[]; canEdit: boolean }) {
  const qc = useQueryClient();
  const [list, setList] = useState<Fallback[]>(route.fallbacks ?? []);
  const [balance, setBalance] = useState<Balance>(route.balance ?? 'off');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const caiva = (id: number) => conns.find((c) => c.id === id)?.source === 'caiva';
  const name = (f: Fallback) => {
    const c = conns.find((x) => x.id === f.connection_id);
    return `${!c ? 'Removed account' : c.source === 'caiva' ? "CAIVA's own model" : c.name} · ${f.model}`;
  };
  const side = caiva(route.connection_id);
  // other enabled models on the same side, once each, not this route's own model and not already listed
  const options = routes.filter((r) => r.enabled && caiva(r.connection_id) === side)
    .map((r) => ({ connection_id: r.connection_id, model: r.model }))
    .filter((f, i, all) => all.findIndex((g) => same(f, g)) === i)
    .filter((f) => !same(f, route) && !list.some((g) => same(f, g)));
  const changed = JSON.stringify(list) !== JSON.stringify(route.fallbacks ?? []) || (list.length > 0 && balance !== (route.balance ?? 'off'));
  const set = (l: Fallback[]) => { setList(l); setMsg(null); };
  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      await putFallbacks(route.id, list, list.length ? balance : 'off');
      await qc.invalidateQueries({ queryKey: QK.routes });
      setMsg('Saved.');
    } catch (e) { setMsg(errText(e)); } finally { setBusy(false); }
  };
  return (
    <li className="flex flex-col gap-1.5 rounded-md border px-3 py-2" style={{ borderColor: T.border }} data-route-fallbacks={route.name}>
      <span className="text-[12px]" style={{ color: T.ink2 }}>
        <code className="font-mono font-semibold" style={{ color: T.text }}>{route.name}</code>
        {route.name !== route.model && <span style={{ color: T.muted }}> → {route.model}</span>}
      </span>
      {list.length ? (
        <ol className="m-0 flex list-none flex-col gap-1 p-0">
          {list.map((f, i) => (
            <li key={`${f.connection_id}-${f.model}`} className="flex items-center gap-1.5 text-[12px]" style={{ color: T.text }}>
              <span className="w-4 text-right tabular-nums" style={{ color: T.muted }}>{i + 1}.</span>
              <span className="min-w-0 flex-1 truncate">{name(f)}</span>
              {canEdit && i > 0 && (
                <button type="button" aria-label={`Try ${f.model} earlier`} className={`rounded p-0.5 ${focusRing}`} style={{ color: T.muted }}
                  onClick={() => set([...list.slice(0, i - 1), f, list[i - 1], ...list.slice(i + 1)])}><ArrowUp size={13} aria-hidden /></button>
              )}
              {canEdit && (
                <button type="button" aria-label={`Remove ${f.model}`} className={`rounded p-0.5 ${focusRing}`} style={{ color: T.muted }}
                  onClick={() => set(list.filter((_, j) => j !== i))}><X size={13} aria-hidden /></button>
              )}
            </li>
          ))}
        </ol>
      ) : <span className="text-[11.5px]" style={{ color: T.muted }}>No backup: if this model fails, the app gets the error.</span>}
      {list.length > 0 && (
        <label className="flex flex-wrap items-center gap-2 text-[12px]" style={{ color: T.ink2 }}>
          Spread calls
          <select value={balance} disabled={!canEdit || busy} onChange={(e) => { setBalance(e.target.value as Balance); setMsg(null); }}
            className={`h-7 rounded-md border px-2 text-[12px] ${focusRing}`} style={{ borderColor: T.border, color: T.text }}>
            {SPREAD.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
          <span className="text-[11.5px]" style={{ color: T.muted }}>
            {balance === 'off' ? 'Backups are used only when this model fails.'
              : balance === 'even' ? 'Calls take turns between this model and its backups; a failed one passes to the next.'
                : 'Each call goes first to whichever answered quickest lately; a failed one passes to the next.'}
          </span>
        </label>
      )}
      {canEdit && (
        <div className="flex flex-wrap items-center gap-2">
          {options.length > 0 && (
            <select value="" aria-label={`Add a backup for ${route.name}`} disabled={busy || list.length >= 5}
              onChange={(e) => { const f = options[Number(e.target.value)]; if (f) set([...list, f]); }}
              className={`h-7 rounded-md border px-2 text-[12px] ${focusRing}`} style={{ borderColor: T.border, color: T.text }}>
              <option value="">{list.length >= 5 ? 'Up to 5 backups' : 'Add a backup…'}</option>
              {options.map((f, i) => <option key={`${f.connection_id}-${f.model}`} value={i}>{name(f)}</option>)}
            </select>
          )}
          {!options.length && !list.length && <span className="text-[11.5px]" style={{ color: T.muted }}>
            {side ? "CAIVA's own model has no other model to fall back to." : 'Add another model (here or on another of your accounts) to use as a backup.'}</span>}
          {changed && <button type="button" disabled={busy} onClick={save} className={`${btn} !py-0.5`} style={{ borderColor: T.base, color: T.base }}>{busy ? 'Saving…' : 'Save'}</button>}
          {msg && <span role="status" className="text-[11.5px] font-semibold" style={{ color: msg === 'Saved.' ? T.success : T.danger }}>{msg}</span>}
        </div>
      )}
    </li>
  );
}

/** The "If it fails, try" list of each model (route) of one account. boxed: inside a Box titled "If it fails, try". */
export function FailoverEditor({ connectionId, boxed = false }: { connectionId: number; boxed?: boolean }) {
  const q = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const routes = q.data?.routes ?? [];
  const mine = routes.filter((r) => r.connection_id === connectionId);
  if (!q.data || !mine.length) return null;
  const caiva = q.data.connections.find((c) => c.id === connectionId)?.source === 'caiva';
  return (
    <section className={`flex flex-col gap-2 ${boxed ? 'px-4 py-3' : 'border-t pt-3'}`} style={{ borderColor: T.border }} aria-label="If it fails, try" data-failover-editor>
      {!boxed && <span className="text-[12px] font-semibold" style={{ color: T.ink2 }}>If it fails, try</span>}
      <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>
        Backups are tried in order when a model cannot be reached, times out, has a server error or is rate limited, before anything
        reaches the app; never once an answer has started. Only {caiva ? "CAIVA's own model" : 'your own AI accounts'} can be a backup here.
        A key made for one account uses only the backups on that account, and only models it may use. Embeddings (search
        vectors) only fail over to the same model on another account, since another model's vectors would not fit the app's index.
      </p>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {mine.map((r) => (
          <RouteBackups key={`${r.id}-${JSON.stringify(r.fallbacks ?? [])}`} route={r} routes={routes} conns={q.data.connections} canEdit={q.data.can_edit} />
        ))}
      </ul>
    </section>
  );
}
