'use client';

/** One AI call in depth: timeline with ms per step, the conversation and the reply (administrators only; every
 *  opening is audited server-side), tokens in / out / total, cost, latency, guardrail verdicts, feature, callsite
 *  and user, request id, copy as JSON, and the two delete levels. */
import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Trash2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { ContentBlock, CopyJson, Hits, Section, Timeline } from '@/components/ai/requestDetail';
import { DecisionChip, Failed, Field, Loading, OutcomeChip, btn, compact, errText, ms, usd, when } from '@/components/ai/ui';
import { T } from '@/lib/interactive/tokens';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, STEPS, deleteCall, getCall, type DeleteLevel } from './_api';

export function CallDrawer({ id, onClose }: { id: number | null; onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.call(id ?? 0), queryFn: () => getCall(id as number), enabled: id != null, staleTime: 30_000 });
  const del = useMutation({
    mutationFn: ({ level }: { level: DeleteLevel }) => deleteCall(id as number, level),
    onSuccess: (_r, { level }) => {
      qc.invalidateQueries({ queryKey: ['ai-calls'] });
      if (level === 'request') onClose();
    },
  });
  const { reset } = del;
  useEffect(() => { reset(); }, [id, reset]);   // a failed delete of one call must not show on the next
  const d = q.data;
  const admin = d != null && d.content_status !== 'restricted';
  const name = d ? `AI call ${d.id}` : '';
  const ask = async (level: DeleteLevel) => {
    if (!d) return;
    const ok = await confirmDialog(level === 'content'
      ? { title: 'Delete prompt and reply', danger: true, confirmLabel: 'Delete prompt and reply',
          message: `The stored prompt and reply of ${name} (${d.feature_label}) will be removed for good. Its metrics (time, tokens, cost, status) stay, so totals do not change.` }
      : { title: 'Delete call', danger: true, confirmLabel: 'Delete call',
          message: `${name} (${d.feature_label}) and its stored prompt and reply will be removed for good. Counts, tokens and cost drop by this one call.` });
    if (ok) del.mutate({ level });
  };
  return (
    <RightSlidePanel isOpen={id != null} onClose={onClose} width="w-full max-w-3xl"
      title={d ? <span>{d.feature_label}</span> : 'AI call'}
      subtitle={d ? `${when(d.created_at)} · ${d.user ?? 'system'} · ${d.model ?? 'unknown model'}` : undefined}
      footer={d ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CopyJson data={d} />
          {admin && (
            <div className="flex flex-wrap gap-2">
              {d.content_status === 'available' && (
                <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: '#FECACA', color: T.danger }} disabled={del.isPending} onClick={() => ask('content')}>
                  <Trash2 size={14} aria-hidden /> Delete prompt and reply
                </button>
              )}
              <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.danger, color: '#fff', background: T.danger }} disabled={del.isPending} onClick={() => ask('request')}>
                <Trash2 size={14} aria-hidden /> Delete call
              </button>
            </div>
          )}
        </div>
      ) : undefined}>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />
        : !d ? <Loading what="the AI call" />
          : (
            <div className="flex flex-col gap-5" data-call-detail>
              {del.isError && <Failed message={errText(del.error, 'delete')} />}
              <div className="flex flex-wrap items-center gap-2">
                <OutcomeChip outcome={d.outcome} />
                {d.error_class && <span className="text-[12.5px] font-semibold" style={{ color: T.danger }}>{d.error_class}</span>}
                <DecisionChip decision={d.guardrail_decision} />
                {d.confidence && <span className="rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ background: T.track, color: T.ink2 }}>Confidence: {d.confidence}</span>}
              </div>
              <dl className="grid grid-cols-[repeat(4,minmax(0,1fr))] gap-x-4 gap-y-2" data-metrics>
                <div><Field k="Tokens in">{compact(d.tokens_in)}</Field></div>
                <div><Field k="Tokens out">{compact(d.tokens_out)}</Field></div>
                <div><Field k="Total tokens">{compact(d.tokens_total)}</Field></div>
                <div><Field k="Cost">{d.cost_usd == null && d.tokens_total ? 'No price set' : usd(d.cost_usd)}</Field></div>
                <div><Field k="Latency">{ms(d.latency_ms)}</Field></div>
                <div><Field k="Tokens / second">{d.tokens_per_s != null ? d.tokens_per_s.toLocaleString() : '—'}</Field></div>
                <div><Field k="Finish reason">{d.finish_reason}</Field></div>
                <div><Field k="Items hidden">{d.redactions ? d.redactions.toLocaleString() : '0'}</Field></div>
              </dl>
              <Section title="Timeline">
                <Timeline timings={d.timings} steps={STEPS} total={d.latency_ms} start="Feature asked"
                  empty="No timing was recorded for this call (it ran before call timelines were kept)." />
              </Section>
              <Section title="Prompt and reply">
                <ContentBlock status={d.content_status} content={d.content} deletedBy={d.content_deleted_by} deletedAt={d.content_deleted_at}
                  noReply={d.outcome === 'blocked' ? 'No reply: a guardrail stopped the call before it reached the model.' : d.outcome === 'error' ? 'No reply: the model call failed.' : undefined}
                  notCaptured="The prompt and reply were not stored: capture is off for this organisation, they passed the retention period, or the call ran before capture was turned on." />
              </Section>
              <Section title="Guardrail verdicts">
                <Hits hits={d.guardrail_hits} empty="No guardrail flagged this call." />
              </Section>
              <Section title="Call">
                <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-1.5">
                  <Field k="Call id"><span className="font-mono">{d.id}</span></Field>
                  <Field k="Request id">{d.request_id ? <span className="font-mono">{d.request_id}</span> : null}</Field>
                  <Field k="Feature">{d.feature_label} <span style={{ color: T.muted }}>({d.feature})</span></Field>
                  <Field k="Module">{d.module}</Field>
                  <Field k="Callsite">{d.callsite ? <span className="font-mono text-[11.5px]">{d.callsite}</span> : null}</Field>
                  <Field k="User">{d.user ?? 'System (background job)'}</Field>
                  <Field k="Page or API">{d.endpoint}</Field>
                  <Field k="Model requested">{d.requested_model}</Field>
                  <Field k="Model that answered">{d.model}</Field>
                  <Field k="Guardrails that acted">{d.guardrails.length ? d.guardrails.join(', ') : null}</Field>
                </dl>
              </Section>
            </div>
          )}
    </RightSlidePanel>
  );
}
