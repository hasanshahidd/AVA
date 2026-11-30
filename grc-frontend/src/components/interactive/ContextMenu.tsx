'use client';

/**
 * <ContextMenu> — the floating menu behind right-click, Shift+F10 and every "⋯" button.
 * Usually opened through useOverlays().showMenu(x, y, items); it can also be rendered directly.
 * Keyboard: ↑/↓ move, Home/End, Enter/Space select, Esc closes. Closes on outside click / scroll / resize.
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { FONT } from './styles';

export type MenuItem =
  | { label: string; icon?: ReactNode; hint?: string; onSelect: () => void; disabled?: boolean; danger?: boolean; checked?: boolean }
  | { separator: true };

export function ContextMenu({ x, y, items, onClose, label = 'Actions' }: { x: number; y: number; items: MenuItem[]; onClose: () => void; label?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ left: x, top: y });
  const restore = useRef<HTMLElement | null>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    setPos({ left: Math.max(8, Math.min(x, window.innerWidth - r.width - 8)), top: Math.max(8, Math.min(y, window.innerHeight - r.height - 8)) });
  }, [x, y, items]);

  useEffect(() => {
    restore.current = document.activeElement as HTMLElement | null;
    ref.current?.querySelector<HTMLElement>('[role^="menuitem"]:not([aria-disabled="true"])')?.focus();
    const away = (e: Event) => { if (!ref.current?.contains(e.target as Node)) onClose(); };
    const t = window.setTimeout(() => {   // after the opening click has finished bubbling
      window.addEventListener('mousedown', away, true);
      window.addEventListener('contextmenu', away, true);
    }, 0);
    window.addEventListener('resize', onClose);
    window.addEventListener('wheel', away, { capture: true, passive: true });
    return () => {
      window.clearTimeout(t);
      window.removeEventListener('mousedown', away, true);
      window.removeEventListener('contextmenu', away, true);
      window.removeEventListener('resize', onClose);
      window.removeEventListener('wheel', away, true);
      restore.current?.focus?.();
    };
  }, [onClose]);

  const onKey = (e: React.KeyboardEvent) => {
    const els = Array.from(ref.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not([aria-disabled="true"])') ?? []);
    const i = els.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); e.stopPropagation(); onClose(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); els[(i + 1) % els.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); els[(i - 1 + els.length) % els.length]?.focus(); }
    else if (e.key === 'Home') { e.preventDefault(); els[0]?.focus(); }
    else if (e.key === 'End') { e.preventDefault(); els[els.length - 1]?.focus(); }
  };

  return createPortal(
    <div ref={ref} role="menu" aria-label={label} data-idash-menu onKeyDown={onKey}
      className="fixed z-[90] min-w-[208px] max-w-[320px] rounded-[10px] border border-[#E2E5EC] bg-white p-1 text-[12.5px] text-[#0F172A] shadow-[0_12px_32px_-8px_rgba(15,23,42,.28)]"
      style={{ ...pos, fontFamily: FONT }}>
      {items.map((it, i) => ('separator' in it ? (
        <div key={i} role="separator" className="my-1 h-px bg-[#EEF1F5]" />
      ) : (
        <button key={i} type="button" role={it.checked == null ? 'menuitem' : 'menuitemcheckbox'} aria-checked={it.checked} aria-disabled={it.disabled || undefined}
          onClick={() => { if (it.disabled) return; onClose(); it.onSelect(); }}
          className={`flex w-full items-center gap-2 rounded-[7px] border-0 bg-transparent px-2.5 py-[6px] text-left outline-none ${it.disabled ? 'cursor-default text-[#94A3B8]' : `cursor-pointer hover:bg-[#F2F6FA] focus:bg-[#EAF2F8] ${it.danger ? 'text-[#B91C1C]' : ''}`}`}>
          <span aria-hidden className="grid h-4 w-4 shrink-0 place-items-center text-[#64748B]">{it.checked ? '✓' : it.icon}</span>
          <span className="min-w-0 flex-1 truncate">{it.label}</span>
          {it.hint && <span className="shrink-0 text-[10.5px] text-[#94A3B8]">{it.hint}</span>}
        </button>
      )))}
    </div>,
    document.body,
  );
}
