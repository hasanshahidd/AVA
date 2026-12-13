'use client';

/** Modal windows of AI Observability: focus moves in and is kept inside (Tab wraps), Esc closes, and focus goes back
 *  to what opened it. `useTrap` for any panel; `Modal` a centred dialog. Private. */
import { useEffect, useId, useRef, type KeyboardEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';

const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]),select,textarea,[tabindex]:not([tabindex="-1"])';

/** Focus the element marked data-autofocus (else the first focusable) on open, keep Tab inside, Esc = onClose. */
export function useTrap(onClose: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const back = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const box = ref.current;
    (box?.querySelector<HTMLElement>('[data-autofocus]') ?? box?.querySelector<HTMLElement>(FOCUSABLE))?.focus();
    return () => back?.focus();
  }, []);
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Escape') { e.stopPropagation(); onClose(); return; }
    if (e.key !== 'Tab' || !ref.current) return;
    const all = Array.from(ref.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    if (!all.length) return;
    const [first, last] = [all[0], all[all.length - 1]];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  return { ref, onKeyDown };
}

/** A centred dialog over a dimmed page; `footer` holds its buttons. */
export function Modal({ title, onClose, children, footer }: { title: string; onClose: () => void; children: ReactNode; footer: ReactNode }) {
  const { ref, onKeyDown } = useTrap(onClose);
  const titleId = useId();
  return createPortal(
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4" data-obs-modal>
      <div className="absolute inset-0 bg-[#0F172A]/40" onClick={onClose} aria-hidden />
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId} onKeyDown={onKeyDown}
        className="relative flex max-h-[85vh] w-full max-w-[480px] flex-col rounded-2xl bg-white shadow-2xl">
        <div className="flex items-start gap-2 px-5 pb-2 pt-4">
          <h2 id={titleId} className="m-0 min-w-0 flex-1 text-[15px] font-semibold" style={{ color: T.text }}>{title}</h2>
          <button type="button" onClick={onClose} aria-label="Close" className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-md hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.muted }}>
            <X size={16} aria-hidden />
          </button>
        </div>
        <div className="min-h-0 overflow-y-auto px-5 pb-3 text-[13px] leading-relaxed" style={{ color: T.ink2 }}>{children}</div>
        <div className="flex justify-end gap-2 border-t px-5 py-3" style={{ borderColor: T.line }}>{footer}</div>
      </div>
    </div>,
    document.body,
  );
}
