'use client';

/** The request detail drawer: timeline with ms per step, the conversation as chat bubbles and the reply
 *  (administrators only; every opening is audited server-side), tokens, cost, timing, guardrail verdicts,
 *  copy as JSON, and the two delete levels. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Trash2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { ContentBlock, CopyJson, Hits, Section, Timeline } from '@/components/ai/requestDetail';
import { T, focusRing } from '@/lib/interactive/tokens';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, STEPS, deleteRequest, errText, errorLabel, getRequest, type DeleteLevel } from './_api';
import { DecisionChip, Failed, Field, Loading, OutcomeChip, btn, compact, ms, when } from '@/components/ai/ui';
import { BlockButton, Cost, Machine, useBlocking } from './_parts';
import { FailedOver } from './_failover';
import { BrandLogo } from '@/components/ui/BrandLogo';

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
  const blocking = useBlocking();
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
          <CopyJson data={d} />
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
                {d.failovers > 0 && <FailedOver n={d.failovers} />}
                {d.stream && <span className="rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ background: T.track, color: T.ink2 }}>Stream</span>}
              </div>
              {d.error_message && <p className="rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }}>{d.error_message}</p>}
              <dl className="grid grid-cols-[repeat(4,minmax(0,1fr))] gap-x-4 gap-y-2" data-metrics>
                <div><Field k="Tokens in">{compact(d.tokens_in)}</Field></div>
                <div><Field k="Tokens out">{compact(d.tokens_out)}</Field></div>
                <div><Field k="Total tokens">{compact(d.tokens_total)}{d.usage_estimated && <span style={{ color: T.muted }} title="The provider sent no usage: estimated from the text length (characters / 4)"> (estimated)</span>}</Field></div>
                <div><Field k="Cost"><Cost cost={d.cost_usd} basis={d.cost_basis} tokens={d.tokens_in} canSet={admin} long /></Field></div>
                <div><Field k="Latency">{ms(d.latency_ms)}</Field></div>
                <div><Field k="Time to first token">{ms(d.ttft_ms)}</Field></div>
                <div><Field k="Tokens / second">{d.tokens_per_s != null ? d.tokens_per_s.toLocaleString() : '—'}</Field></div>
                <div><Field k="Finish reason">{d.finish_reason}</Field></div>
              </dl>
              <Section title="Timeline">
                <Timeline timings={d.timings} steps={STEPS} total={d.latency_ms} start="Received"
                  empty="No timing was recorded (the call was refused before it reached a route)." />
              </Section>
              {d.attempts.length > 0 && (
                <Section title="Tried first (failed over)">
                  <ol className="m-0 flex list-decimal flex-col gap-1 pl-5 text-[12.5px]" data-attempts>
                    {d.attempts.map((a, i) => (
                      <li key={i} style={{ color: T.ink2 }}>
                        <span className="font-mono" style={{ color: T.text }}>{a.model}</span> · {a.account}: {errorLabel(a.error_class)}{a.status ? ` (${a.status})` : ''} after {ms(a.ms)}
                        <span className="block text-[11.5px]" style={{ color: T.muted }}>{a.message}</span>
                      </li>
                    ))}
                    <li style={{ color: T.ink2 }}><span className="font-mono" style={{ color: T.text }}>{d.model}</span> · {d.account?.label ?? 'Removed account'}: {d.outcome === 'error' ? 'failed too (the error above)' : 'answered'}</li>
                  </ol>
                </Section>
              )}
              <Section title="Prompt and reply">
                <ContentBlock status={d.content_status} content={d.content} deletedBy={d.content_deleted_by} deletedAt={d.content_deleted_at}
                  notCaptured="The prompt and reply were not stored: capture is off for this key or for the tenant, they passed the retention period, or the call was refused before its body was read." />
              </Section>
              <Section title="Guardrail verdicts">
                <Hits hits={d.guardrail_hits} empty={d.guardrail_mode ? 'No guardrail flagged this call.' : 'Guardrails did not run (the call was refused first).'} />
              </Section>
              <Section title="Call">
                <dl className="grid grid-cols-[150px_1fr] gap-x-4 gap-y-1.5">
                  <Field k="Request id"><span className="font-mono">{d.request_id}</span></Field>
                  <Field k="Key">{d.key_name}</Field>
                  <Field k="App">{d.app_tag}</Field>
                  <Field k="User">{d.user}</Field>
                  <Field k="PC / server">
                    <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span title={d.machine === 'Unknown machine' ? 'No inventory asset has this address' : undefined}><Machine machine={d.machine} ip={d.client_ip} host={d.host} inline /></span>
                      <BlockButton b={blocking} ip={d.client_ip} hostId={d.host?.id ?? null} name={d.machine ?? d.client_ip ?? 'this PC'} small />
                    </span>
                  </Field>
                  <Field k="Endpoint">{d.endpoint}</Field>
                  <Field k="Model requested">{d.route}</Field>
                  <Field k="Model behind it">{d.model && <BrandLogo kind="model" id={d.model} name={d.model} size={14} decorative className="mr-1.5 align-[-3px]" />}{d.model}{d.provider ? ` · ${d.provider_label ?? d.provider}` : ''}</Field>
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
