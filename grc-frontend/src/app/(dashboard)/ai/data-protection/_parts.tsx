'use client';

/** Small pieces the Data protection tabs share: kind colours and chips, on/off and rule chips, the browser's answer
 *  badge, a copy button, a card (the AI pages' Box) and the save bar of an edit-in-place form. Private. */
import { useState, type ReactNode } from 'react';
import { Ban, Check, CheckCircle2, Copy, TriangleAlert } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { btn, primary } from '@/components/ai/ui';
import type { BrowserAction, KindKey, RuleMode } from './_api';

export { Box } from '../../admin/ai-guardrails/_box';

export const KIND_TONE: Record<KindKey, { ink: string; bg: string }> = {
  secret: { ink: '#B91C1C', bg: '#FEF2F2' }, card: { ink: '#9A3412', bg: '#FFF1E7' }, cnic: { ink: '#6D28D9', bg: '#F3EEFF' },
  iban: { ink: '#1D4ED8', bg: '#E9F0FE' }, ntn: { ink: '#0F766E', bg: '#E6F6F4' }, passport: { ink: '#A21CAF', bg: '#FBEFFC' },
  ssn: { ink: '#92400E', bg: '#FEF4E4' }, email: { ink: '#0369A1', bg: '#E6F4FB' }, person: { ink: '#475569', bg: '#F1F5F9' },
};
const toneOf = (k: string) => KIND_TONE[k as KindKey] ?? KIND_TONE.person;

export function KindChip({ kind, label, n }: { kind: string; label: string; n?: number }) {
  const t = toneOf(kind);
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: t.ink, background: t.bg }}>
      {label}{n != null && <span className="tabular-nums">× {n.toLocaleString()}</span>}
    </span>
  );
}

/** A found item inside text: the kind's name in its colour, never the value. */
export function MaskMark({ kind, label }: { kind: string; label: string }) {
  const t = toneOf(kind);
  return (
    <mark className="mx-px rounded px-1 py-px font-sans text-[11.5px] font-semibold not-italic" style={{ color: t.ink, background: t.bg, boxShadow: `inset 0 0 0 1px ${t.ink}33` }}>
      {label}
    </mark>
  );
}

export function OnOff({ on, onLabel = 'On', offLabel = 'Off' }: { on: boolean; onLabel?: string; offLabel?: string }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-bold"
      style={on ? { color: T.success, background: '#ECFDF5' } : { color: T.ink2, background: T.track }}>
      <span className="h-1.5 w-1.5 rounded-full" style={{ background: on ? T.success : T.faint }} aria-hidden />{on ? onLabel : offLabel}
    </span>
  );
}

const MODE_TONE: Record<RuleMode, { c: string; bg: string; l: string }> = {
  block: { c: '#9A3412', bg: '#FFF1E7', l: 'Block' }, warn: { c: '#92400E', bg: '#FEF4E4', l: 'Warn' }, off: { c: T.muted, bg: T.track, l: 'Off' },
};
export function ModeChip({ mode }: { mode: RuleMode }) {
  const m = MODE_TONE[mode] ?? MODE_TONE.off;
  return <span className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: m.c, background: m.bg }}>{m.l}</span>;
}

const ACTION_TONE: Record<BrowserAction, { c: string; bg: string; l: string; icon: typeof Ban; say: string }> = {
  block: { c: '#9A3412', bg: '#FFF1E7', l: 'Block', icon: Ban, say: 'The browser would stop this and ask the person to mask it or cancel.' },
  warn: { c: '#92400E', bg: '#FEF4E4', l: 'Warn', icon: TriangleAlert, say: 'The browser would warn first; the person can mask it, cancel, or send anyway if you allow that.' },
  allow: { c: T.success, bg: '#ECFDF5', l: 'Allow', icon: CheckCircle2, say: 'The browser would let this through: nothing your rules stop was found.' },
};
export function ActionBadge({ action, big }: { action: BrowserAction; big?: boolean }) {
  const a = ACTION_TONE[action] ?? ACTION_TONE.allow;
  const I = a.icon;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-md font-bold ${big ? 'px-2.5 py-1 text-[13px]' : 'px-1.5 py-0.5 text-[11px]'}`} style={{ color: a.c, background: a.bg }}>
      <I size={big ? 15 : 12} aria-hidden />{a.l}
    </span>
  );
}
export const actionSay = (a: BrowserAction) => (ACTION_TONE[a] ?? ACTION_TONE.allow).say;

export function CopyButton({ text, label = 'Copy', what }: { text: string; label?: string; what?: string }) {
  const [done, setDone] = useState(false);
  const [failed, setFailed] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); setFailed(false); setTimeout(() => setDone(false), 2000); }
    catch { setFailed(true); }
  };
  return (
    <button type="button" onClick={copy} className={`${btn} inline-flex items-center gap-1.5 bg-white`} style={{ borderColor: T.border, color: T.ink2 }}
      aria-label={what ? `${label} ${what}` : label}>
      {done ? <Check size={13} aria-hidden style={{ color: T.success }} /> : <Copy size={13} aria-hidden />}
      <span aria-live="polite">{done ? 'Copied' : failed ? 'Select and copy' : label}</span>
    </button>
  );
}

/** Save / Cancel at the foot of an edit-in-place form. */
export function SaveBar({ dirty, ok, busy, onCancel, saveLabel = 'Save', note }: {
  dirty: boolean; ok: boolean; busy: boolean; onCancel: () => void; saveLabel?: string; note?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center justify-end gap-2 border-t pt-3" style={{ borderColor: T.line }}>
      {note && <span className="mr-auto text-[11.5px]" style={{ color: T.muted }}>{note}</span>}
      <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={onCancel} disabled={busy}>Cancel</button>
      <button type="submit" className={primary} style={{ background: T.base }} disabled={!dirty || !ok || busy}>{busy ? 'Saving…' : saveLabel}</button>
    </div>
  );
}

/** A label: value line of a place card. */
export function Line({ k, children }: { k: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 text-[12.5px]">
      <dt style={{ color: T.muted }}>{k}</dt>
      <dd className="m-0 text-right font-semibold" style={{ color: T.text }}>{children}</dd>
    </div>
  );
}

export const LINK = `font-semibold hover:underline ${focusRing}`;
