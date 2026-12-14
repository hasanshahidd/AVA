'use client';

/** Shared pieces of the LLM evaluations pages about where answers come from: the real-usage source marks (AI gateway /
 *  AI Observability, the sidebar's icons), a test's kind in words, and links back to a real-usage item's source.
 *  Private file: not a route. */
import { Activity, Network, type LucideIcon } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { SIDE_LABEL, type Experiment, type Meta, type Origin, type RealSource } from './_api';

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

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** A PC's name as Inventory gives it (the host name when the PC is not linked). */
export function pcName(meta: Meta | undefined, host: string | null | undefined): string | null {
  if (!host) return null;
  return meta?.real_usage.observability.hosts.find((h) => h.host === host)?.name ?? host;
}

/** Where a test's answers came from, in words: main ("PC FIN-LT-04 · claude-code · amna · last 1 day") and count
 *  ("12 conversations, 40 prompts" / "40 calls" / "25 questions"). */
export function sourceText(e: Experiment, meta?: Meta): { main: string; count: string } {
  const f = e.source_filter ?? {};
  const prompts = e.usage?.prompts || e.total;
  const period = `last ${plural(f.days ?? 7, 'day')}`;
  if (e.data_source === 'observability') {
    const picked = f.session_ids?.length ? plural(f.session_ids.length, 'conversation') + ' picked' : null;
    const main = [f.host ? `PC ${pcName(meta, f.host)}` : 'Every PC', f.app ?? 'every app', f.person, period, picked].filter(Boolean).join(' · ');
    const convs = e.usage?.conversations;
    return { main, count: [convs != null && plural(convs, 'conversation'), plural(prompts, 'prompt')].filter(Boolean).join(', ') };
  }
  if (e.data_source === 'gateway') {
    const key = f.key_id != null ? meta?.real_usage.gateway.keys.find((k) => k.id === f.key_id)?.name ?? `#${f.key_id}` : null;
    const main = [f.side && SIDE_LABEL[f.side], key ? `key ${key}` : 'Every key', f.user && `user ${f.user}`, f.app_tag ? `app ${f.app_tag}` : 'every app',
      (f.model || f.route) && `model ${f.model || f.route}`, period].filter(Boolean).join(' · ');
    return { main, count: plural(prompts, 'call') };
  }
  return { main: kindLabel(e), count: plural(e.total, 'question') };
}

/** The model(s) that answered: "claude-opus-5-5", or "claude-opus-5-5 +1" with every name in title. */
export function modelsText(e: Experiment): { text: string; title: string } {
  if (!e.data_source) return { text: e.target.model, title: e.target.model };
  const ms = e.usage?.models ?? [];
  if (!ms.length) return { text: '—', title: 'No answer scored yet' };
  return { text: ms.length > 1 ? `${ms[0]} +${ms.length - 1}` : ms[0], title: ms.join(', ') };
}
