'use client';

/** The request detail drawer: timeline with ms per step, the conversation as chat bubbles and the reply
 *  (administrators only; every opening is audited server-side), tokens, cost, timing, guardrail verdicts,
 *  copy as JSON, and the two delete levels. */
import { useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Copy, Lock, Trash2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { confirmDialog } from '../../helpdesk/_confirm';
import {
  QK, STEPS, deleteRequest, errText, errorLabel, getRequest, type ChatMessage, type Content, type DeleteLevel,
  type RequestDetail,
} from './_api';
import { DecisionChip, Failed, Field, Loading, OutcomeChip, btn, compact, dateOnly, ms, usd, when } from './_ui';

function Section({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-[12px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{title}</h3>{right}
      </div>
      {children}
    </section>
  );
}

function Timeline({ d }: { d: RequestDetail }) {
  const total = Math.max(d.latency_ms ?? 0, ...Object.values(d.timings).map((v) => v ?? 0));
  const steps = STEPS.filter(([k]) => d.timings[k] != null).map(([k, label]) => ({ k, label, at: d.timings[k] as number }))
    .sort((a, b) => a.at - b.at);
  if (!steps.length) return <p className="text-[12px]" style={{ color: T.muted }}>No timing was recorded (the call was refused before it reached a route).</p>;
  let prev = 0;
  return (
    <ol className="flex flex-col gap-1" data-timeline>
      <li className="grid grid-cols-[150px_1fr_64px_64px] items-center gap-2 text-[11px] font-semibold" style={{ color: T.muted }}>
        <span>Step</span><span /><span className="text-right">Step</span><span className="text-right">At</span>
      </li>
      <li className="grid grid-cols-[150px_1fr_64px_64px] items-center gap-2 text-[12px]">
        <span style={{ color: T.text }}>Received</span><span /><span /><span className="text-right tabular-nums" style={{ color: T.muted }}>0 ms</span>
      </li>
      {steps.map((s) => {
        const from = prev;
        prev = Math.max(prev, s.at);
        const left = total ? (from / total) * 100 : 0;
        const width = total ? Math.max(0.8, ((s.at - from) / total) * 100) : 0;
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

function Conversation({ c }: { c: Content }) {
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
      ) : <p className="text-[12px]" style={{ color: T.muted }}>No reply (the call ended before the model answered).</p>}
      <p className="text-[11.5px]" style={{ color: T.muted }}>
        Secrets are always masked before storing{c.secrets_masked ? ` (${c.secrets_masked} masked here)` : ''}; personal data {c.pii_masked ? 'was masked too' : 'was kept as sent'}.
        {(c.request_truncated || c.reply_truncated) && ` The ${c.request_truncated && c.reply_truncated ? 'request and reply were' : c.request_truncated ? 'request was' : 'reply was'} cut to 64 KB.`}
      </p>
    </div>
  );
}

function ContentBlock({ d }: { d: RequestDetail }) {
  if (d.content_status === 'available' && d.content) return <Conversation c={d.content} />;
  const msg = d.content_status === 'restricted'
    ? 'Content visible to administrators.'
    : d.content_status === 'deleted'
      ? `Content deleted by ${d.content_deleted_by ?? 'an administrator'} on ${dateOnly(d.content_deleted_at)}.`
      : 'The prompt and reply were not stored: capture is off for this key or for the tenant, they passed the retention period, or the call was refused before its body was read.';
  return (
    <p className="flex items-start gap-2 rounded-lg border px-3 py-2.5 text-[12.5px]" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }} data-content-status={d.content_status}>
      {d.content_status === 'restricted' && <Lock size={14} className="mt-0.5 shrink-0" aria-hidden />}{msg}
    </p>
  );
}

function Hits({ d }: { d: RequestDetail }) {
  if (!d.guardrail_hits.length) return <p className="text-[12px]" style={{ color: T.muted }}>{d.guardrail_mode ? 'No guardrail flagged this call.' : 'Guardrails did not run (the call was refused first).'}</p>;
  return (
    <ul className="flex flex-col gap-1.5">
      {d.guardrail_hits.map((h, i) => (
        <li key={`${h.stage}:${h.guardrail}:${i}`} className="rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: T.border }}>
          <span className="font-semibold" style={{ color: T.text }}>{h.guardrail}</span>
          <span style={{ color: T.muted }}> · {h.stage === 'prompt' ? 'on the prompt' : 'on the reply'} · {h.action}{h.would ? ` (would ${h.would})` : ''}{h.count > 1 ? ` · ${h.count}×` : ''}</span>
          {h.detail && <span className="block" style={{ color: T.ink2 }}>{h.detail}</span>}
        </li>
      ))}
    </ul>
  );
}

function CopyJson({ d }: { d: RequestDetail }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }}
      onClick={async () => { await navigator.clipboard.writeText(JSON.stringify(d, null, 2)); setDone(true); setTimeout(() => setDone(false), 1500); }}>
      {done ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}{done ? 'Copied' : 'Copy as JSON'}
    </button>
  );
}

export function RequestDrawer({ id, onClose }: { id: number | null; onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.request(id ?? 0), queryFn: () => getRequest(id as number), enabled: id != null, staleTime: 30_000 });
  const del = useMutation({
    mutationFn: ({ level }: { level: DeleteLevel }) => deleteRequest(id as number, level),
    onSuccess: (_r, { level }) => {
      qc.invalidateQueries({ queryKey: ['ai-gateway'] });
      if (level === 'request') onClose();
    },
  });
  const d = q.data;
  const admin = d != null && d.content_status !== 'restricted';
  const ask = async (level: DeleteLevel) => {
    if (!d) return;
    const ok = await confirmDialog(level === 'content'
      ? { title: 'Delete prompt and reply', danger: true, confirmLabel: 'Delete prompt and reply',
          message: `The stored prompt and reply of request ${d.request_id} will be removed for good. Its metrics (time, tokens, cost, status) stay, so totals do not change.` }
      : { title: 'Delete request', danger: true, confirmLabel: 'Delete request',
          message: `Request ${d.request_id} and its stored prompt and reply will be removed for good. Counts, tokens and cost drop by this one call.` });
    if (ok) del.mutate({ level });
  };
  return (
    <RightSlidePanel isOpen={id != null} onClose={onClose} width="w-full max-w-3xl"
      title={d ? <span className="font-mono text-[15px]">{d.request_id}</span> : 'Request'}
      subtitle={d ? `${when(d.created_at)} · ${d.route ?? 'no route'} · ${d.key_name ?? 'unknown key'}` : undefined}
      footer={d ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CopyJson d={d} />
          {admin && (
            <div className="flex flex-wrap gap-2">
              {d.content_status === 'available' && (
                <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: '#FECACA', color: T.danger }} disabled={del.isPending} onClick={() => ask('content')}>
                  <Trash2 size={14} aria-hidden /> Delete prompt and reply
                </button>
              )}
              <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.danger, color: '#fff', background: T.danger }} disabled={del.isPending} onClick={() => ask('request')}>
                <Trash2 size={14} aria-hidden /> Delete request
              </button>
            </div>
          )}
        </div>
      ) : undefined}>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />
        : !d ? <Loading what="the request" />
          : (
            <div className="flex flex-col gap-5" data-request-detail>
              {del.isError && <Failed message={errText(del.error, 'delete')} />}
              <div className="flex flex-wrap items-center gap-2">
                <OutcomeChip outcome={d.outcome} code={d.status_code} />
                {d.error_class && <span className="text-[12.5px] font-semibold" style={{ color: T.danger }}>{errorLabel(d.error_class)}</span>}
                <DecisionChip decision={d.guardrail_decision} />
                {d.stream && <span className="rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ background: T.track, color: T.ink2 }}>Stream</span>}
              </div>
              {d.error_message && <p className="rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }}>{d.error_message}</p>}
              <dl className="grid grid-cols-[repeat(4,minmax(0,1fr))] gap-x-4 gap-y-2" data-metrics>
                <div><Field k="Tokens in">{compact(d.tokens_in)}</Field></div>
                <div><Field k="Tokens out">{compact(d.tokens_out)}</Field></div>
                <div><Field k="Total tokens">{compact(d.tokens_total)}{d.usage_estimated && <span style={{ color: T.muted }} title="The provider sent no usage: estimated from the text length (characters / 4)"> (estimated)</span>}</Field></div>
                <div><Field k="Cost">{d.cost_usd == null && d.tokens_in != null ? 'No price set' : usd(d.cost_usd)}</Field></div>
                <div><Field k="Latency">{ms(d.latency_ms)}</Field></div>
                <div><Field k="Time to first token">{ms(d.ttft_ms)}</Field></div>
                <div><Field k="Tokens / second">{d.tokens_per_s != null ? d.tokens_per_s.toLocaleString() : '—'}</Field></div>
                <div><Field k="Finish reason">{d.finish_reason}</Field></div>
              </dl>
              <Section title="Timeline"><Timeline d={d} /></Section>
              <Section title="Prompt and reply"><ContentBlock d={d} /></Section>
              <Section title="Guardrail verdicts"><Hits d={d} /></Section>
              <Section title="Call">
                <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-1.5">
                  <Field k="Request id"><span className="font-mono">{d.request_id}</span></Field>
                  <Field k="Key">{d.key_name}</Field>
                  <Field k="App">{d.app_tag}</Field>
                  <Field k="User">{d.user}</Field>
                  <Field k="Endpoint">{d.endpoint}</Field>
                  <Field k="Model requested">{d.route}</Field>
                  <Field k="Route's model">{d.model}{d.provider ? ` · ${d.provider}` : ''}</Field>
                  <Field k="Model that answered">{d.upstream_model}</Field>
                  <Field k="Guardrail mode">{d.guardrail_mode === 'observed' ? 'Observed (stream passed through, reply checked afterwards)'
                    : d.guardrail_mode === 'buffered' ? 'Enforced (stream buffered, checked, then sent)' : d.guardrail_mode === 'enforced' ? 'Enforced' : null}</Field>
                </dl>
              </Section>
            </div>
          )}
    </RightSlidePanel>
  );
}
