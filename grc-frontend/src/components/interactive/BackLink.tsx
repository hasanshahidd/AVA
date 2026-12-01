'use client';

/**
 * <BackLink> — the one in-app "Back". It names and returns to the place the user really came from
 * (same tab, filters, open drill drawer, scroll), not a fixed parent. `fallback` is the logical parent, used
 * only when the page was opened directly. docs/interactive/NAVIGATION.md
 *
 *   <BackLink fallback="/assets?tab=inventory" fallbackLabel="Inventory register" />
 *   -> [‹ Back to Inventory overview › Hosts · External]
 *
 * It looks the same on every detail page (owner): an accent button, white text, a ‹ icon, header-button height,
 * with a hover and a focus state. Callers' classes only place it (margins); their colours and sizes are ignored.
 */
import type { CSSProperties, ReactNode } from 'react';
import { useBackTarget } from '@/lib/interactive/nav';

const BUTTON = 'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg bg-[#005B96] px-3 text-[12.5px] font-semibold leading-none text-white no-underline shadow-sm transition-colors hover:bg-[#014A81] hover:text-white hover:no-underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#005B96]';
// only placement survives from a caller's className (margins, self-alignment); colour / size / underline do not
const placement = (c?: string) => (c || '').split(/\s+/).filter((t) => /^-?(m[trblxy]?-|self-|order-)/.test(t)).join(' ');

export function BackLink({ fallback, fallbackLabel, prefix = 'Back to ', className, style }: {
  fallback: string; fallbackLabel?: string;
  /** kept for callers; every Back shows the same ‹ icon */
  icon?: ReactNode;
  /** words before the origin; pass '' to show the origin alone */
  prefix?: string;
  className?: string; style?: CSSProperties;
}) {
  const b = useBackTarget(fallback, fallbackLabel);
  const { margin, marginTop, marginBottom, marginLeft, marginRight, alignSelf } = style ?? {};
  return (
    <a href={b.href} onClick={b.onClick} data-back-link data-back-via={b.viaHistory ? 'history' : 'link'} title={`Back to ${b.label}`}
      className={`${BUTTON} ${placement(className)}`.trim()}
      style={{ maxWidth: '100%', cursor: 'pointer', width: 'fit-content', margin, marginTop, marginBottom, marginLeft, marginRight, alignSelf }}>
      <span aria-hidden style={{ fontSize: 15, lineHeight: 1, marginTop: -1 }}>‹</span>
      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{prefix}{b.label}</span>
    </a>
  );
}
