'use client';

/** The session page's one control row: the view (Chat / Steps / Tools and files), search (administrators), the time
 *  range (24 h … whole chat, custom dates) and one Filter button (errors, rule hits, who began the turn, every step
 *  open). Under it, for a session read off a PC: what of this app is copied from the PC and how older days get copied.
 *  Private. */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { CheckCircle2, Clock, Filter, Loader2, Search, XCircle } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import type { Source } from '../../_api';
import { gb, hostOf, recentReady } from '../../_reading';
import { CustomRange, Segmented, shortWhen } from '../../_ui';
import { RANGE_CHIPS, chatRange, type ChatFilter, type ChatRange } from './_feed';

/** Who began the turns shown: everyone, a person, or a background task / another session / the AI itself. */
export type Who = 'all' | 'person' | 'background';
export type View = 'chat' | 'steps' | 'tools';
export type Shown = { who: Who; expand: boolean };

function RangeChips({ f, pick, custom }: { f: ChatFilter; pick: (r: ChatRange) => void; custom: (since?: string, until?: string) => void }) {
  const isCustom = !f.range && !!(f.since || f.until);
  return (
    <div role="group" aria-label="Time range" className="flex flex-wrap items-center gap-1.5" data-chat-range>
      {RANGE_CHIPS.map((c) => {
        const on = f.range === c.v || (c.v === 'all' && !f.range && !isCustom);
        return (
          <button key={c.v} type="button" aria-pressed={on} onClick={() => pick(c.v)}
            className={`rounded-full border px-2.5 py-[2px] text-[11.5px] font-semibold ${focusRing}`}
            style={on ? { borderColor: T.base, background: T.base, color: '#fff' } : { borderColor: T.border, background: '#fff', color: T.ink2 }}>
            {c.label}
          </button>
        );
      })}
      <CustomRange since={f.since} until={f.until} active={isCustom} onApply={custom} />
    </div>
  );
}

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

const WHO: { v: Who; label: string }[] = [
  { v: 'all', label: 'Everyone' }, { v: 'person', label: 'Prompts a person typed' }, { v: 'background', label: 'Background (tasks, other sessions, the AI itself)' },
];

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
  const on = (f.only ? 1 : 0) + (chat && shown.who !== 'all' ? 1 : 0) + (chat && shown.expand ? 1 : 0);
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
              <p className={head} style={{ color: T.muted }}>Begun by</p>
              {WHO.map((o) => <Choice key={o.v} on={shown.who === o.v} onClick={() => setShown({ ...shown, who: o.v })}>{o.label}</Choice>)}
              <p className={head} style={{ color: T.muted }}>Steps</p>
              <label className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1 text-[12.5px] hover:bg-[#F1F4F6]" style={{ color: T.text }}>
                <input type="checkbox" checked={shown.expand} onChange={(e) => setShown({ ...shown, expand: e.target.checked })} />
                Show every tool step (long runs not folded)
              </label>
            </>
          )}
          {on > 0 && (
            <button type="button" onClick={() => { set({ only: undefined }); setShown({ who: 'all', expand: false }); }}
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
      {timed && <RangeChips f={f} pick={(r) => set(chatRange(r))} custom={(since, until) => set({ since, until, range: since || until ? undefined : 'all' })} />}
      {timed && <span className="ml-auto"><FilterMenu f={f} set={set} shown={shown} setShown={setShown} chat={view === 'chat'} /></span>}
      {!timed && <span className="text-[12px]" style={{ color: T.muted }}>The whole session: which tools the AI used, its costliest and slowest prompts, and what it touched.</span>}
    </div>
  );
}

/** What of this app CAIVA has copied from the PC, in one line: who copies it and how often, the last 24 hours, and the
 *  older days (copied only when someone asks for them, with "Read back to…" in the line below this one). */
export function Coverage({ source }: { source: Source }) {
  const y = source.sync;
  if (!y) return null;
  const host = hostOf(source);
  const by = y.origin === 'agentless' ? 'the agentless scan, at each scan' : 'the CAIVA agent, every minute';
  const pc = y.pc?.state;
  const r = y.range;
  const olderDone = !!r && r.total != null && (r.left ?? 0) <= 0;
  const recent = y.ahead == null
    ? <span>whole history {y.percent != null ? `${Math.round(y.percent)}% copied` : 'being measured'}</span>
    : recentReady(source)
      ? <span className="inline-flex items-center gap-1" style={{ color: T.success }}><CheckCircle2 size={12} aria-hidden />last 24 h copied</span>
      : pc === 'removed' || pc === 'offline' ? <span>last 24 h: {gb(y.ahead)} not copied yet</span>
        : <span className="inline-flex items-center gap-1" style={{ color: T.base }}><Loader2 size={12} className="animate-spin" aria-hidden />last 24 h: {gb(y.ahead)} still to copy</span>;
  const older = y.ahead == null ? null : olderDone ? `older days copied back to ${shortWhen(r?.since)}`
    : r ? `older days back to ${shortWhen(r.since)} asked for (see below)` : 'older days: not copied unless asked for (pick a longer range)';
  return (
    <p className="m-0 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[12px]" style={{ color: T.ink2 }} data-session-coverage>
      {pc === 'removed' ? <XCircle size={13} aria-hidden style={{ color: T.danger }} /> : pc === 'offline' ? <Clock size={13} aria-hidden style={{ color: T.muted }} /> : null}
      <span><b style={{ color: T.text }}>{host}</b>: copied by {by}</span>
      {y.at && <span style={{ color: T.muted }}>(last {shortWhen(y.at)})</span>}
      {pc === 'removed' && <b style={{ color: T.danger }}>· its agent was removed: nothing new is copied</b>}
      {pc === 'offline' && <span>· the PC is off or offline{y.pc?.at ? ` since ${shortWhen(y.pc.at)}` : ''}</span>}
      <span>·</span>{recent}{older && <span>· {older}</span>}
    </p>
  );
}

