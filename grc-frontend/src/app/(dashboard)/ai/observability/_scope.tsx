'use client';

/** The monitoring tabs' "where and what" filters, built to hold thousands of PCs: a PC search box (the server returns
 *  at most 20 matches), an App list (the distinct apps across the estate, or on the picked PC) and a Model list.
 *  An old ?source= link (one app on one PC) shows as a chip that clears. Private. */
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ChevronDown, Monitor, X } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getFilterOptions, searchPcs, type PcHit, type Source } from './_api';

const SEARCH_DELAY_MS = 250;
export const SELECT = `max-w-[260px] rounded-md border bg-white px-2 py-1 text-[12.5px] font-normal ${focusRing}`;
const FILTER_LABEL = 'flex items-center gap-1.5 text-[12px] font-semibold';

/** Type-ahead PC picker: the server searches names and IPs; nothing is listed until the box opens. */
function PcPicker({ picked, total, stream, onPick }: { picked: PcHit | null; total: number; stream: string; onPick: (id: number | null) => void }) {
  const [text, setText] = useState('');
  const [typed, setTyped] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const list = useId();
  useEffect(() => { const t = setTimeout(() => setTyped(text.trim()), SEARCH_DELAY_MS); return () => clearTimeout(t); }, [text]);
  useEffect(() => setActive(0), [typed]);
  useEffect(() => {
    if (!open) return undefined;
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', away);
    return () => document.removeEventListener('mousedown', away);
  }, [open]);
  const q = useQuery({ queryKey: QK.pcs(typed, stream), queryFn: () => searchPcs(typed, stream), enabled: open, placeholderData: keepPreviousData });
  const rows = q.data?.rows ?? [];
  const choose = (id: number | null) => { onPick(id); setText(''); setOpen(false); };
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setActive((i) => Math.min(i + 1, rows.length - 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((i) => Math.max(i - 1, 0)); }
    else if (e.key === 'Enter' && open && rows[active]) { e.preventDefault(); choose(rows[active].host_id); }
    else if (e.key === 'Escape') setOpen(false);
  };

  if (picked) {
    return (
      <span className="inline-flex max-w-[280px] items-center gap-1.5 rounded-md border bg-white py-1 pl-2 pr-1 text-[12.5px]" style={{ borderColor: T.border, color: T.text }} data-obs-pc-picked={picked.host_id}>
        <Monitor size={13} aria-hidden style={{ color: T.base }} />
        <span className="truncate font-semibold" title={picked.ip ? `${picked.name} · ${picked.ip}` : picked.name}>{picked.name}</span>
        <button type="button" onClick={() => choose(null)} className={`rounded p-0.5 hover:bg-slate-100 ${focusRing}`} aria-label={`Clear PC ${picked.name}`}>
          <X size={13} aria-hidden style={{ color: T.muted }} />
        </button>
      </span>
    );
  }
  return (
    <div ref={box} className="relative" data-obs-pc-filter>
      <input type="text" role="combobox" aria-expanded={open} aria-controls={list} aria-autocomplete="list" aria-label="PC"
        aria-activedescendant={open && rows[active] ? `${list}-${rows[active].host_id}` : undefined}
        value={text} onChange={(e) => { setText(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)} onClick={() => setOpen(true)} onKeyDown={onKey}
        placeholder={total ? `All PCs (${total.toLocaleString()}): pick or type` : 'All PCs'}
        className={`w-[250px] cursor-pointer rounded-md border bg-white py-1 pl-2 pr-7 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }} />
      <ChevronDown size={14} aria-hidden className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2" style={{ color: T.muted }} />
      {open && (
        <ul id={list} role="listbox" className="absolute left-0 top-full z-30 mt-1 max-h-[320px] w-[300px] overflow-auto rounded-md border bg-white py-1 text-[12.5px] shadow-lg" style={{ borderColor: T.border }}>
          {rows.map((r, i) => (
            <li key={r.host_id} id={`${list}-${r.host_id}`} role="option" aria-selected={i === active} onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => { e.preventDefault(); choose(r.host_id); }}
              className="flex cursor-pointer items-center justify-between gap-2 px-2.5 py-1.5" style={i === active ? { background: T.track } : undefined}>
              <span className="min-w-0 truncate"><span className="font-semibold" style={{ color: T.text }}>{r.name}</span>
                {r.ip && <span style={{ color: T.muted }}> · {r.ip}</span>}</span>
              <span className="shrink-0 text-[11px] tabular-nums" style={{ color: T.muted }}>{r.apps} app{r.apps === 1 ? '' : 's'}</span>
            </li>
          ))}
          <li className="px-2.5 py-1.5 text-[11.5px]" style={{ color: T.muted }} aria-live="polite">
            {q.isFetching && !rows.length ? 'Searching…' : q.isError ? 'Could not search the PCs.'
              : !rows.length ? `No PC matches “${typed}”.` : q.data && q.data.total > rows.length
                ? `First ${rows.length} of ${q.data.total.toLocaleString()}: type more to narrow` : `${rows.length} PC${rows.length === 1 ? '' : 's'}`}
          </li>
        </ul>
      )}
    </div>
  );
}

export function ScopeFilters({ hostId, sourceId, app, model, stream, gatewayHint, sources, set }: {
  hostId: number | null; sourceId: number | null; app: string; model: string; stream: string; gatewayHint: boolean;
  /** only to name an old ?source= link's app; the filters never list sources */
  sources: Source[];
  set: { host: (v: string | null) => void; source: (v: string | null) => void; app: (v: string | null) => void; model: (v: string | null) => void };
}) {
  const o = useQuery({ queryKey: QK.filterOptions(hostId, stream), queryFn: () => getFilterOptions(hostId, stream), placeholderData: keepPreviousData });
  const apps = o.data?.apps ?? [];
  const models = o.data?.models ?? [];
  const src = sourceId ? sources.find((s) => s.id === sourceId) : null;
  const all = gatewayHint ? ', and the AI gateway' : '';
  return (
    <>
      <PcPicker picked={hostId ? o.data?.pc ?? { host_id: hostId, name: `PC ${hostId}`, ip: null, apps: 0 } : null} total={o.data?.pcs_total ?? 0} stream={stream}
        onPick={(id) => { set.host(id ? String(id) : null); set.source(null); }} />
      <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
        <span className="sr-only">App</span>
        <select value={app} onChange={(e) => set.app(e.target.value || null)} className={SELECT} style={{ borderColor: T.border }} data-obs-app-filter>
          <option value="">All apps{all}</option>
          {app && !apps.some((a) => a.key === app) && <option value={app}>{app}</option>}
          {apps.map((a) => <option key={a.key} value={a.key}>{a.label}{hostId ? '' : ` (${a.pcs.toLocaleString()} PC${a.pcs === 1 ? '' : 's'})`}</option>)}
        </select>
      </label>
      {(models.length > 0 || model) && (
        <label className={FILTER_LABEL} style={{ color: T.ink2 }}>
          <span className="sr-only">Model</span>
          <select value={model} onChange={(e) => set.model(e.target.value || null)} className={SELECT} style={{ borderColor: T.border }} data-obs-model-filter
            title="The apps that called this model (their whole sessions)">
            <option value="">All models</option>
            {model && !models.some((m) => m.model === model) && <option value={model}>{model}</option>}
            {models.map((m) => <option key={m.model} value={m.model}>{m.model}</option>)}
          </select>
        </label>
      )}
      {sourceId && (
        <span className="inline-flex items-center gap-1 rounded-md border bg-white py-1 pl-2 pr-1 text-[12px]" style={{ borderColor: T.border, color: T.ink2 }} data-obs-source-chip>
          One app: <b className="max-w-[180px] truncate">{src ? `${src.label}${src.host_asset_name || src.host_name ? ` · ${src.host_asset_name || src.host_name}` : ''}` : `source ${sourceId}`}</b>
          <button type="button" onClick={() => set.source(null)} className={`rounded p-0.5 hover:bg-slate-100 ${focusRing}`} aria-label="Clear the app filter">
            <X size={13} aria-hidden style={{ color: T.muted }} />
          </button>
        </span>
      )}
    </>
  );
}
