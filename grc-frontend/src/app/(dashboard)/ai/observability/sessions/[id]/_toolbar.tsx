'use client';

/** The session page's one control row: the view (Chat / Steps / Tools and files), search (administrators) and one
 *  Filter button (errors, rule hits, every step open). A session always shows its whole chat; the time range, and what
 *  of the app is copied from the PC, are on the Sessions list. Private. */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Filter, ScrollText, Search } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Segmented } from '../../_ui';
import type { ChatFilter } from './_feed';

export type View = 'chat' | 'steps' | 'tools';
/** expand: every run of steps open; logs: every prompt's log lines shown (steps, sub-agents, background tasks, notices). */
export type Shown = { expand: boolean; logs: boolean };

function Choice({ on, onClick, children }: { on: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" role="menuitemradio" aria-checked={on} onClick={onClick}
      className={`flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-[12.5px] hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.text }}>
      <span className="flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border" style={{ borderColor: on ? T.base : T.border }} aria-hidden>
        {on && <span className="h-2 w-2 rounded-full" style={{ background: T.base }} />}
      </span>
      {children}
    </button>
  );
}

/** One button for every filter; the number on it = filters on. Esc or a click outside closes it. */
function FilterMenu({ f, set, shown, setShown, chat }: { f: ChatFilter; set: (p: Partial<ChatFilter>) => void; shown: Shown; setShown: (s: Shown) => void; chat: boolean }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const out = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', out);
    return () => document.removeEventListener('mousedown', out);
  }, [open]);
  const on = (f.only ? 1 : 0) + (chat && shown.expand ? 1 : 0);
  const head = 'px-2 pb-0.5 pt-1.5 text-[10.5px] font-bold uppercase tracking-[.05em]';
  return (
    <div ref={box} className="relative" onKeyDown={(e) => { if (e.key === 'Escape') setOpen(false); }} data-session-filter>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-haspopup="menu"
        className={`inline-flex h-[28px] items-center gap-1.5 rounded-md border px-2.5 text-[12px] font-semibold ${focusRing}`}
        style={on ? { borderColor: T.base, background: T.soft, color: T.base } : { borderColor: T.border, background: '#fff', color: T.ink2 }}>
        <Filter size={13} aria-hidden />Filter{on > 0 && <span className="rounded-full px-1.5 text-[10.5px] text-white" style={{ background: T.base }}>{on}</span>}
      </button>
      {open && (
        <div role="menu" className="absolute right-0 top-[32px] z-30 w-[300px] rounded-lg border bg-white p-1.5 shadow-lg" style={{ borderColor: T.border }}>
          <p className={head} style={{ color: T.muted }}>Prompts</p>
          <Choice on={!f.only} onClick={() => set({ only: undefined })}>All prompts</Choice>
          <Choice on={f.only === 'errors'} onClick={() => set({ only: 'errors' })}>Only those with errors</Choice>
          <Choice on={f.only === 'rule_hits'} onClick={() => set({ only: 'rule_hits' })}>Only those with rule hits</Choice>
          {chat && (
            <>
              <p className={head} style={{ color: T.muted }}>Steps</p>
              <label className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1 text-[12.5px] hover:bg-[#F1F4F6]" style={{ color: T.text }}>
                <input type="checkbox" checked={shown.expand} onChange={(e) => setShown({ ...shown, expand: e.target.checked })} />
                Open every run of steps
              </label>
            </>
          )}
          {on > 0 && (
            <button type="button" onClick={() => { set({ only: undefined }); setShown({ ...shown, expand: false }); }}
              className={`mt-1 w-full rounded-md px-2 py-1 text-left text-[12px] font-semibold hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.base }}>
              Clear filters
            </button>
          )}
        </div>
      )}
    </div>
  );
}

export function SessionToolbar({ views, view, setView, f, setF, canSearch, shown, setShown }: {
  views: readonly { value: View; label: string }[]; view: View; setView: (v: View) => void;
  f: ChatFilter; setF: (f: ChatFilter) => void; canSearch: boolean; shown: Shown; setShown: (s: Shown) => void;
}) {
  const [draft, setDraft] = useState(f.q ?? '');
  useEffect(() => setDraft(f.q ?? ''), [f.q]);
  const set = (patch: Partial<ChatFilter>) => setF({ ...f, ...patch, start: undefined });
  const timed = view !== 'tools';
  return (
    <div className="flex scroll-mt-2 flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-white px-3 py-2" style={{ borderColor: T.border }} data-obs-views>
      <Segmented label="View" value={view} options={views} onChange={setView} />
      {canSearch && view === 'chat' && (
        <form role="search" className="relative" onSubmit={(e) => { e.preventDefault(); set({ q: draft.trim() || undefined }); }}>
          <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
          <input type="search" value={draft} onChange={(e) => { setDraft(e.target.value); if (!e.target.value && f.q) set({ q: undefined }); }}
            placeholder="Search the chat" aria-label="Search the prompts, answers and tool text (press Enter)"
            className={`h-[28px] w-[190px] rounded-md border bg-white pl-7 pr-2 text-[12px] ${focusRing}`} style={{ borderColor: T.border, color: T.text }} />
        </form>
      )}
      {view === 'chat' && (
        <button type="button" onClick={() => setShown({ ...shown, logs: !shown.logs })} aria-pressed={shown.logs} data-chat-all-logs
          title="Logs: every step, sub-agent, background task and app notice between a prompt and its answer"
          className={`ml-auto inline-flex h-[28px] items-center gap-1.5 rounded-md border px-2.5 text-[12px] font-semibold ${focusRing}`}
          style={shown.logs ? { borderColor: T.base, background: T.soft, color: T.base } : { borderColor: T.border, background: '#fff', color: T.ink2 }}>
          <ScrollText size={13} aria-hidden />{shown.logs ? 'Hide all logs' : 'Show all logs'}
        </button>
      )}
      {timed && <span className={view === 'chat' ? '' : 'ml-auto'}><FilterMenu f={f} set={set} shown={shown} setShown={setShown} chat={view === 'chat'} /></span>}
      {!timed && <span className="text-[12px]" style={{ color: T.muted }}>The whole session: which tools the AI used, its costliest and slowest prompts, and what it touched.</span>}
    </div>
  );
}
