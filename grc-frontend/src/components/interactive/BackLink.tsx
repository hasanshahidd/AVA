'use client';

/**
 * <BackLink> — the one in-app "Back". It names and returns to the place the user really came from
 * (same tab, filters, open drill drawer, scroll), not a fixed parent. `fallback` is the logical parent, used
 * only when the page was opened directly. docs/interactive/NAVIGATION.md
 *
 *   <BackLink fallback="/assets?tab=inventory" fallbackLabel="Inventory register" />
 *   -> "‹ Back to Inventory overview › Hosts · External"
 */
import type { CSSProperties, ReactNode } from 'react';
import { useBackTarget } from '@/lib/interactive/nav';

export function BackLink({ fallback, fallbackLabel, icon = '‹', prefix = 'Back to ', className, style }: {
  fallback: string; fallbackLabel?: string;
  /** leading glyph or icon node */
  icon?: ReactNode;
  /** words before the origin; pass '' to show the origin alone */
  prefix?: string;
  className?: string; style?: CSSProperties;
}) {
  const b = useBackTarget(fallback, fallbackLabel);
  return (
    <a href={b.href} onClick={b.onClick} data-back-link data-back-via={b.viaHistory ? 'history' : 'link'} title={`Back to ${b.label}`}
      className={className} style={{ display: 'inline-flex', alignItems: 'center', gap: 4, maxWidth: '100%', cursor: 'pointer', ...style }}>
      {icon}<span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{prefix}{b.label}</span>
    </a>
  );
}
