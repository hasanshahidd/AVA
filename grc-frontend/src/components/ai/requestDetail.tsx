'use client';

/** Pieces of an AI request detail drawer shared by the customer gateway (/ai/gateway) and CAIVA's own AI calls
 *  (/admin/ai-usage): section heading, timeline with ms per step, the conversation as chat bubbles and the reply,
 *  the content notice (restricted / deleted / not captured), guardrail verdicts and copy as JSON. */
import { useState, type ReactNode } from 'react';
import { Check, Copy, Lock } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { btn, dateOnly } from './ui';

export type ChatMessage = {
  role: string; content?: string | { type?: string; text?: string }[] | null; name?: string; tool_call_id?: string;
  tool_calls?: { id?: string; type?: string; function?: { name?: string; arguments?: string } }[];
};
export type ToolCall = { id: string | null; name: string | null; arguments: string | null };
/** A side is a string only when masking failed (MASKING_FAILED): the text was then not stored. */
export type Content = {
  request: { messages?: ChatMessage[]; tools?: unknown[]; input?: string[] } | string | null;
  reply: { content?: string | null; tool_calls?: ToolCall[]; blocked?: boolean; vectors?: number; dimensions?: number } | string | null;
  request_truncated: boolean; reply_truncated: boolean; pii_masked: boolean; secrets_masked: number;
};
export type ContentStatus = 'available' | 'restricted' | 'deleted' | 'not_captured';
/** A guardrail verdict. stage is set by the customer gateway (prompt / answer side). */
export type Hit = { stage?: 'prompt' | 'answer'; guardrail: string; mode: string; action: string; would?: string; detail: string; count: number };

export function Section({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-[12px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{title}</h3>{right}
      </div>
      {children}
    </section>
  );
}

/** Steps in time order with the ms each took; `steps` names the keys of `timings` in display order. */
export function Timeline({ timings, steps, total, empty, start = 'Received' }: {
  timings: Record<string, number | undefined>; steps: readonly (readonly [string, string])[]; total: number | null;
  empty: string; start?: string;
}) {
  const end = Math.max(total ?? 0, ...Object.values(timings).map((v) => v ?? 0));
  const rows = steps.filter(([k]) => timings[k] != null).map(([k, label]) => ({ k, label, at: timings[k] as number }))
    .sort((a, b) => a.at - b.at);
  if (!rows.length) return <p className="text-[12px]" style={{ color: T.muted }}>{empty}</p>;
  let prev = 0;
  return (
    <ol className="flex flex-col gap-1" data-timeline>
      <li className="grid grid-cols-[150px_1fr_64px_64px] items-center gap-2 text-[11px] font-semibold" style={{ color: T.muted }}>
        <span>Step</span><span /><span className="text-right">Step</span><span className="text-right">At</span>
      </li>
      <li className="grid grid-cols-[150px_1fr_64px_64px] items-center gap-2 text-[12px]">
        <span style={{ color: T.text }}>{start}</span><span /><span /><span className="text-right tabular-nums" style={{ color: T.muted }}>0 ms</span>
      </li>
      {rows.map((s) => {
        const from = prev;
        prev = Math.max(prev, s.at);
        const left = end ? (from / end) * 100 : 0;
        const width = end ? Math.max(0.8, ((s.at - from) / end) * 100) : 0;
        return (
          <li key={s.k} className="grid grid-cols-[150px_1fr_64px_64px] items-center gap-2 text-[12px]" data-step={s.k}>
            <span style={{ color: T.text }}>{s.label}</span>
            <span className="relative h-2 rounded-full" style={{ background: T.track }} aria-hidden>
              <span className="absolute inset-y-0 rounded-full" style={{ left: `${Math.min(left, 99)}%`, width: `${Math.min(width, 100 - Math.min(left, 99))}%`, background: s.k === 'output_guardrails' || s.k === 'input_guardrails' ? '#7C3AED' : T.base }} />
            </span>
            <span className="text-right tabular-nums" style={{ color: T.ink2 }}>+{Math.max(0, s.at - from).toLocaleString()} ms</span>
            <span className="text-right tabular-nums" style={{ color: T.muted }}>{s.at.toLocaleString()} ms</span>
          </li>
        );
      })}
    </ol>
  );
}

const textOf = (c: ChatMessage['content']): string =>
  typeof c === 'string' ? c : Array.isArray(c) ? c.map((p) => (p && typeof p === 'object' && 'text' in p ? p.text ?? '' : `[${p?.type ?? 'part'}]`)).join('\n') : '';

const ROLE: Record<string, { label: string; align: 'start' | 'end' | 'full'; bg: string; border: string }> = {
  system: { label: 'System', align: 'full', bg: '#F8FAFC', border: '#E2E8F0' },
  developer: { label: 'Developer', align: 'full', bg: '#F8FAFC', border: '#E2E8F0' },
  user: { label: 'User', align: 'end', bg: '#EAF2FB', border: '#C9DDF2' },
  assistant: { label: 'Assistant', align: 'start', bg: '#FFFFFF', border: '#E2E8F0' },
  tool: { label: 'Tool result', align: 'start', bg: '#FBF7EE', border: '#EBDDBF' },
};

function Bubble({ role, text, calls, reply, name }: { role: string; text: string; calls?: { name?: string | null; arguments?: string | null }[]; reply?: boolean; name?: string }) {
  const r = ROLE[role] ?? ROLE.assistant;
  return (
    <div className={`flex ${r.align === 'end' ? 'justify-end' : 'justify-start'}`} data-bubble={role}>
      <div className={`${r.align === 'full' ? 'w-full' : 'max-w-[88%]'} rounded-xl border px-3 py-2`} style={{ background: reply ? '#F3F8FD' : r.bg, borderColor: reply ? T.base : r.border }}>
        <p className="mb-0.5 text-[10.5px] font-bold uppercase tracking-[.05em]" style={{ color: reply ? T.base : T.muted }}>
          {reply ? 'Reply' : r.label}{name ? ` · ${name}` : ''}
        </p>
        {text && <p className={`whitespace-pre-wrap break-words text-[12.5px] ${role === 'tool' ? 'font-mono text-[11.5px]' : ''}`} style={{ color: T.text }}>{text}</p>}
        {calls?.map((c, i) => (
          <pre key={`${i}:${c.name ?? ''}`} className="mt-1 whitespace-pre-wrap break-all rounded-md px-2 py-1 font-mono text-[11px]" style={{ background: T.track, color: T.ink2 }}>
            {`${c.name ?? 'tool'}(${c.arguments ?? ''})`}
          </pre>
        ))}
      </div>
    </div>
  );
}

export function Conversation({ c, noReply = 'No reply (the call ended before the model answered).' }: { c: Content; noReply?: string }) {
  if (typeof c.request === 'string' || typeof c.reply === 'string') {
    return (
      <p className="rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: '#FED7AA', background: '#FFF7ED', color: '#9A3412' }} data-masking-failed>
        Masking failed for this request, so its prompt and reply were not stored. The metrics above are complete.
      </p>
    );
  }
  const msgs = c.request?.messages ?? [];
  const reply = c.reply;
  return (
    <div className="flex flex-col gap-2" data-conversation>
      {msgs.map((m, i) => (
        <Bubble key={`m${i}:${m.role}`} role={m.role} name={m.name} text={textOf(m.content)}
          calls={m.tool_calls?.map((t) => ({ name: t.function?.name, arguments: t.function?.arguments }))} />
      ))}
      {c.request?.input?.map((t, i) => <Bubble key={`in${i}`} role="user" text={t} />)}
      {reply?.blocked ? (
        <p className="rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: '#FED7AA', background: '#FFF7ED', color: '#9A3412' }}>
          A guardrail stopped the reply, so it was not kept.
        </p>
      ) : reply?.vectors != null ? (
        <p className="text-[12px]" style={{ color: T.muted }}>Answered with {reply.vectors} embedding vector(s) of {reply.dimensions} dimensions (vectors are not stored).</p>
      ) : reply ? (
        <Bubble role="assistant" reply text={reply.content ?? ''} calls={reply.tool_calls?.map((t) => ({ name: t.name, arguments: t.arguments }))} />
      ) : <p className="text-[12px]" style={{ color: T.muted }}>{noReply}</p>}
      <p className="text-[11.5px]" style={{ color: T.muted }}>
        Secrets are always masked before storing{c.secrets_masked ? ` (${c.secrets_masked} masked here)` : ''}; personal data {c.pii_masked ? 'was masked too' : 'was kept as sent'}.
        {(c.request_truncated || c.reply_truncated) && ` The ${c.request_truncated && c.reply_truncated ? 'request and reply were' : c.request_truncated ? 'request was' : 'reply was'} cut to 64 KB.`}
      </p>
    </div>
  );
}

/** The prompt and reply, or why they are not shown. */
export function ContentBlock({ status, content, deletedBy, deletedAt, notCaptured, noReply }: {
  status: ContentStatus; content: Content | null; deletedBy: string | null; deletedAt: string | null; notCaptured: string; noReply?: string;
}) {
  if (status === 'available' && content) return <Conversation c={content} noReply={noReply} />;
  const msg = status === 'restricted'
    ? 'Content visible to administrators.'
    : status === 'deleted'
      ? `Content deleted by ${deletedBy ?? 'an administrator'} on ${dateOnly(deletedAt)}.`
      : notCaptured;
  return (
    <p className="flex items-start gap-2 rounded-lg border px-3 py-2.5 text-[12.5px]" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }} data-content-status={status}>
      {status === 'restricted' && <Lock size={14} className="mt-0.5 shrink-0" aria-hidden />}{msg}
    </p>
  );
}

export function Hits({ hits, empty }: { hits: Hit[]; empty: string }) {
  if (!hits.length) return <p className="text-[12px]" style={{ color: T.muted }}>{empty}</p>;
  return (
    <ul className="flex flex-col gap-1.5">
      {hits.map((h, i) => (
        <li key={`${h.stage ?? ''}:${h.guardrail}:${i}`} className="rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: T.border }}>
          <span className="font-semibold" style={{ color: T.text }}>{h.guardrail}</span>
          <span style={{ color: T.muted }}>{h.stage ? ` · ${h.stage === 'prompt' ? 'on the prompt' : 'on the reply'}` : ''} · {h.action}{h.would ? ` (would ${h.would})` : ''}{h.count > 1 ? ` · ${h.count}×` : ''}</span>
          {h.detail && <span className="block" style={{ color: T.ink2 }}>{h.detail}</span>}
        </li>
      ))}
    </ul>
  );
}

export function CopyJson({ data }: { data: unknown }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }}
      onClick={async () => { await navigator.clipboard.writeText(JSON.stringify(data, null, 2)); setDone(true); setTimeout(() => setDone(false), 1500); }}>
      {done ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}{done ? 'Copied' : 'Copy as JSON'}
    </button>
  );
}
