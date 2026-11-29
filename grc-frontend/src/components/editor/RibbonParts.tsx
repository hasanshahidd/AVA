"use client";

// Small building blocks for the Word-style ribbon: buttons, groups, drop-downs
// (rendered in a portal so a scrolling ribbon or a modal never clips them),
// colour grids and the Insert Table grid.
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ChevronDown } from "lucide-react";

export const ICON = 15;
export const BIG = 22;
const keep = (e: React.MouseEvent) => e.preventDefault(); // keep the editor selection

export function RBtn({ label, onClick, active, disabled, children, wide, className = "" }: {
  label: string; onClick: () => void; active?: boolean; disabled?: boolean; children: ReactNode; wide?: boolean; className?: string;
}) {
  return (
    <button type="button" title={label} aria-label={label} aria-pressed={active} disabled={disabled}
      onMouseDown={keep} onClick={onClick}
      className={`inline-flex h-7 ${wide ? "px-1.5 gap-1" : "w-7"} items-center justify-center rounded-[3px] text-[12px] text-slate-700 disabled:opacity-35 disabled:hover:bg-transparent ${active ? "bg-[#c5dcf2] ring-1 ring-[#8db6dd]" : "hover:bg-[#e1e6ee]"} ${className}`}>
      {children}
    </button>
  );
}

/** A tall button with a caption under the icon (Paste, Table, Pictures...). */
export function BigBtn({ label, icon, onClick, active }: { label: string; icon: ReactNode; onClick?: () => void; active?: boolean }) {
  return (
    <button type="button" title={label} onMouseDown={keep} onClick={onClick} aria-pressed={active}
      className={`flex h-[58px] min-w-[46px] flex-col items-center justify-center gap-0.5 rounded-[3px] px-1.5 text-[11px] leading-tight text-slate-700 ${active ? "bg-[#c5dcf2] ring-1 ring-[#8db6dd]" : "hover:bg-[#e1e6ee]"}`}>
      {icon}<span className="whitespace-nowrap">{label}</span>
    </button>
  );
}

export function RGroup({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={label} className="flex shrink-0 flex-col border-r border-[#d5dae2] px-2 last:border-r-0">
      <div className="flex min-h-[60px] items-center gap-1">{children}</div>
      <div className="pt-0.5 text-center text-[10.5px] text-slate-500">{label}</div>
    </div>
  );
}

export const Row = ({ children }: { children: ReactNode }) => <div className="flex items-center gap-0.5">{children}</div>;
export const Rows = ({ children }: { children: ReactNode }) => <div className="flex flex-col gap-1">{children}</div>;

/** Button that opens a floating panel. `children` receives `close`. */
export function Dropdown({ label, trigger, children, active, wide, caret = true, big }: {
  label: string; trigger: ReactNode; children: (close: () => void) => ReactNode; active?: boolean; wide?: boolean; caret?: boolean; big?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ top: 0, left: 0 });
  useLayoutEffect(() => {
    if (!open || !btn.current) return;
    const r = btn.current.getBoundingClientRect();
    const width = panel.current?.offsetWidth || 220;
    setPos({ top: r.bottom + 2, left: Math.max(8, Math.min(r.left, window.innerWidth - width - 8)) });
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!panel.current?.contains(t) && !btn.current?.contains(t)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") { e.preventDefault(); setOpen(false); } };
    const onScroll = (e: Event) => { if (!panel.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onScroll);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onScroll);
    };
  }, [open]);
  const close = () => setOpen(false);
  return (
    <>
      <button ref={btn} type="button" title={label} aria-label={label} aria-haspopup="true" aria-expanded={open}
        onMouseDown={keep} onClick={() => setOpen((o) => !o)}
        className={big
          ? `flex h-[58px] min-w-[46px] flex-col items-center justify-center gap-0.5 rounded-[3px] px-1.5 text-[11px] leading-tight text-slate-700 ${open || active ? "bg-[#c5dcf2]" : "hover:bg-[#e1e6ee]"}`
          : `inline-flex h-7 items-center justify-center gap-0.5 rounded-[3px] text-[12px] text-slate-700 ${wide ? "px-1.5" : "px-1"} ${open || active ? "bg-[#c5dcf2]" : "hover:bg-[#e1e6ee]"}`}>
        {trigger}{caret && <ChevronDown size={11} className="text-slate-500" />}
      </button>
      {open && typeof document !== "undefined" && createPortal(
        <div ref={panel} role="dialog" aria-label={label} style={{ top: pos.top, left: pos.left }}
          className="fixed z-[1000] min-w-[160px] rounded-md border border-slate-200 bg-white p-1.5 text-[13px] text-slate-700 shadow-lg">
          {children(close)}
        </div>,
        document.body,
      )}
    </>
  );
}

export function MenuItem({ onClick, children, active }: { onClick: () => void; children: ReactNode; active?: boolean }) {
  return (
    <button type="button" onMouseDown={keep} onClick={onClick}
      className={`flex w-full items-center gap-2 rounded px-2 py-1 text-left hover:bg-slate-100 ${active ? "font-semibold text-[#005B96]" : ""}`}>
      {children}
    </button>
  );
}

// Word's theme + standard colour rows.
export const FONT_COLORS = [
  "#000000", "#ffffff", "#44546a", "#4472c4", "#ed7d31", "#a5a5a5", "#ffc000", "#5b9bd5", "#70ad47", "#7f7f7f",
  "#c00000", "#ff0000", "#ffc000", "#ffff00", "#92d050", "#00b050", "#00b0f0", "#0070c0", "#002060", "#7030a0",
];
export const HIGHLIGHTS = [
  "#ffff00", "#00ff00", "#00ffff", "#ff00ff", "#0000ff", "#ff0000", "#000080", "#008080",
  "#008000", "#800080", "#800000", "#808000", "#808080", "#c0c0c0", "#000000",
];
export const SHADES = ["#f2f2f2", "#d9d9d9", "#dbe5f1", "#deeaf6", "#fbe4d5", "#fff2cc", "#e2efd9", "#ede2f6", "#fde9e7", "#e7e6e6"];

export function ColorGrid({ colors, onPick, noneLabel, onNone, cols = 10 }: {
  colors: string[]; onPick: (c: string) => void; noneLabel: string; onNone: () => void; cols?: number;
}) {
  return (
    <div className="w-[228px]">
      <button type="button" onMouseDown={keep} onClick={onNone} className="mb-1.5 w-full rounded px-2 py-1 text-left text-[12px] hover:bg-slate-100">{noneLabel}</button>
      <div className="grid gap-1" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
        {colors.map((c, i) => (
          <button key={c + i} type="button" title={c} aria-label={`Colour ${c}`} onMouseDown={keep} onClick={() => onPick(c)}
            className="h-[18px] w-[18px] rounded-[2px] border border-slate-300 hover:scale-110" style={{ background: c }} />
        ))}
      </div>
      <label className="mt-2 flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-[12px] hover:bg-slate-100">
        More colours…
        <input type="color" className="h-5 w-8 cursor-pointer border-0 bg-transparent p-0" onChange={(e) => onPick(e.target.value)} />
      </label>
    </div>
  );
}

/** Hover-to-size grid, like Word's Insert Table. */
export function TableGrid({ onPick }: { onPick: (rows: number, cols: number) => void }) {
  const [hover, setHover] = useState({ r: 0, c: 0 });
  const R = 8, C = 10;
  return (
    <div onMouseLeave={() => setHover({ r: 0, c: 0 })}>
      <div className="mb-1 text-[12px] text-slate-600">{hover.r ? `${hover.c} × ${hover.r} Table` : "Insert Table"}</div>
      <div className="grid gap-[3px]" style={{ gridTemplateColumns: `repeat(${C}, 16px)` }}>
        {Array.from({ length: R * C }, (_, i) => {
          const r = Math.floor(i / C) + 1, c = (i % C) + 1;
          const on = r <= hover.r && c <= hover.c;
          return (
            <button key={i} type="button" aria-label={`${c} by ${r} table`} onMouseDown={keep}
              onMouseEnter={() => setHover({ r, c })} onFocus={() => setHover({ r, c })} onClick={() => onPick(r, c)}
              className={`h-4 w-4 border ${on ? "border-[#e28d3b] bg-[#fde3c8]" : "border-slate-300 bg-white"}`} />
          );
        })}
      </div>
    </div>
  );
}
