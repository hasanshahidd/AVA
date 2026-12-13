'use client';

/** A chat line's delete: a small trash button at its top-right corner, shown on hover or keyboard focus, that asks
 *  inline ("Delete this message? It can't be undone.") before deleting. Private. */
import { useContext, useRef, useState, type ReactNode } from 'react';
import { Trash2 } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { DeleteContext } from './_detail_ctx';

/** `small`: a one-line row (a tool step), the button sized to it. */
export function Deletable({ ids, what, children, className = '', small = false }: {
  ids: number[]; what: string; children: ReactNode; className?: string; small?: boolean;
}) {
  const remove = useContext(DeleteContext);
  const [asking, setAsking] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  if (!remove || !ids.length) return <>{children}</>;
  const confirm = () => {
    box.current?.closest<HTMLElement>('[data-chat-turn]')?.focus({ preventScroll: true });   // the line goes away: focus stays near it
    remove(ids);
  };
  return (
    <div ref={box} className={`group/del relative min-w-0 ${className}`} data-chat-deletable>
      {children}
      {!asking && (
        <button type="button" onClick={() => setAsking(true)} aria-label={`Delete this ${what}`} title={`Delete this ${what}`}
          className={`absolute z-10 flex items-center ${small ? 'right-0.5 top-0.5 h-5 w-5' : 'right-1 top-1 h-6 w-6'} justify-center rounded-md border bg-white opacity-0 shadow-sm transition-opacity hover:bg-[#FEF2F2] focus-visible:opacity-100 group-hover/del:opacity-100 ${focusRing}`}
          style={{ borderColor: T.border, color: T.danger }} data-chat-delete>
          <Trash2 size={12} aria-hidden />
        </button>
      )}
      {asking && (
        <div role="group" aria-label={`Delete this ${what}`} className="mt-1 flex flex-wrap items-center gap-2 rounded-md border px-2 py-1 text-[11.5px]"
          style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }}
          onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); setAsking(false); } }}>
          <span className="font-semibold">Delete this {what}? It can&apos;t be undone.</span>
          {/* eslint-disable-next-line jsx-a11y/no-autofocus -- the question was just opened by this keyboard user */}
          <button type="button" autoFocus onClick={confirm} className={`rounded border-0 px-2 py-[1px] font-semibold text-white ${focusRing}`} style={{ background: T.danger }}>Delete</button>
          <button type="button" onClick={() => setAsking(false)} className={`rounded border bg-white px-2 py-[1px] font-semibold ${focusRing}`} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
        </div>
      )}
    </div>
  );
}
