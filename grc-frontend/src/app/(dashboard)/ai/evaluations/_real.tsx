'use client';

/** Shared pieces of the LLM evaluations pages about where answers come from: the real-usage source marks (AI gateway /
 *  AI Observability, the sidebar's icons), a test's kind in words, and links back to a real-usage item's source.
 *  Private file: not a route. */
import { Activity, Network, type LucideIcon } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import type { Experiment, Origin, RealSource } from './_api';

export const SOURCE_ICON: Record<RealSource, LucideIcon> = { gateway: Network, observability: Activity };
export const SOURCE_NAME: Record<RealSource, string> = { gateway: 'AI gateway calls', observability: 'AI Observability conversations' };
export const SOURCE_HREF: Record<RealSource, string> = { gateway: '/ai/gateway', observability: '/ai/observability' };
/** Where each source turns on keeping prompt and reply text. */
export const SOURCE_SETTINGS: Record<RealSource, { href: string; label: string }> = {
  gateway: { href: '/ai/gateway?tab=settings', label: 'AI gateway → Settings ("Store prompts and replies")' },
  observability: { href: '/ai/observability?settings=1', label: 'AI Observability → Settings ("Keep prompt, reply and tool text")' },
};

/** The source's mark in a square tile, sized like BrandLogo so the two line up in a row. */
export function SourceMark({ src, size = 16, on = true, className = '' }: { src: RealSource; size?: number; on?: boolean; className?: string }) {
  const Icon = SOURCE_ICON[src];
  return (
    <span aria-hidden className={`inline-grid shrink-0 place-items-center ${className}`}
      style={{ width: size, height: size, borderRadius: Math.round((size * 7) / 26), background: on ? T.base : T.soft, color: on ? '#fff' : T.base }}>
      <Icon size={Math.round(size * 0.62)} strokeWidth={2.25} />
    </span>
  );
}

/** "One question" | "Question set: Branch FAQ v2" | "Real usage: AI gateway" | "Real usage: AI Observability" */
export function kindLabel(e: Pick<Experiment, 'kind' | 'dataset'>): string {
  if (e.kind === 'question') return 'One question';
  if (e.kind === 'gateway') return 'Real usage: AI gateway';
  if (e.kind === 'observability') return 'Real usage: AI Observability';
  return `Question set: ${e.dataset.name ?? '—'}${e.dataset.version ? ` v${e.dataset.version}` : ''}`;
}

/** The page a real-usage answer came from: its AI Observability conversation or its AI gateway request. */
export function originHref(o: Origin | null | undefined): string | null {
  if (o?.session_id) return `/ai/observability/sessions/${o.session_id}`;
  if (o?.request_id) return `/ai/gateway?tab=activity&view=requests&req=${o.request_id}`;
  return null;
}
