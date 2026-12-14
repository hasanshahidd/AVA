'use client';

/** One answer card of an LLM evaluation test: the question and the answer as a chat (answers drawn as Markdown), each
 *  scorer on one line (the reason shown for failed ones), and a person's good / bad mark on failed answers. Used by the
 *  test's answers page and by one AI Observability conversation's page. Private file: not a route. */
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { MD } from '../observability/sessions/[id]/_timeline';
import { useState, type ReactNode } from 'react';
import Link from 'next/link';
import { Bot, ChevronDown, ChevronUp, ExternalLink, Lock, ThumbsDown, ThumbsUp, User } from 'lucide-react';
import { focusRing, T } from '@/lib/interactive/tokens';
import { api, errText, score, when, type ExperimentFull, type MetricResult, type Result, type Scorer } from './_api';
import { GuardChips } from './_guard';
import { BTN, Chip, INPUT, PRIMARY } from './_ui';
import { originHref } from './_real';

/** "≥ 0.7" / "≤ 0.5" */
export const mark = (s: Pick<Scorer, 'direction' | 'threshold'>) => `${s.direction === 'higher' ? '≥' : '≤'} ${s.threshold}`;
const shown = (m?: MetricResult) => (m?.label ?? score(m?.score));

/** A person's good / bad mark on one answer ("bad" needs a reason). */
export function ReviewBar({ e, r, canEdit, onSaved }: { e: ExperimentFull; r: Result; canEdit: boolean; onSaved: () => void }) {
  const [verdict, setVerdict] = useState<'good' | 'bad' | null>(null);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async (v: 'good' | 'bad' | null, why?: string) => {
    setBusy(true); setErr(null);
    try { await api.review(e.id, r.id, { verdict: v, reason: why?.trim() || null }); setVerdict(null); setReason(''); onSaved(); }
    catch (x) { setErr(errText(x, 'mark this answer')); } finally { setBusy(false); }
  };
  if (r.review) {
    const good = r.review.verdict === 'good';
    return (
      <div className="flex flex-wrap items-center gap-2 text-[12px]" data-ai-eval-review={r.review.verdict}>
        <Chip ink={good ? T.success : T.danger} bg={good ? '#ECFDF5' : '#FDECEC'}>{good ? <ThumbsUp size={11} aria-hidden /> : <ThumbsDown size={11} aria-hidden />}&nbsp;Marked {r.review.verdict}</Chip>
        {r.review.reason && <span style={{ color: T.ink2 }}>{r.review.reason}</span>}
        <span style={{ color: T.muted }}>{r.review.by} · {when(r.review.at)}</span>
        {canEdit && <button type="button" disabled={busy} onClick={() => save(null)} className={`text-[11.5px] font-semibold underline ${focusRing}`} style={{ color: T.muted }}>Undo</button>}
      </div>
    );
  }
  if (!canEdit) return null;
  return (
    <form className="flex flex-wrap items-center gap-2 text-[12px]" onSubmit={(ev) => { ev.preventDefault(); if (verdict) save(verdict, reason); }} data-ai-eval-review-form="">
      <span className="font-semibold" style={{ color: T.ink2 }}>Your verdict:</span>
      <button type="button" aria-pressed={verdict === 'good'} onClick={() => setVerdict('good')} className={BTN} style={{ borderColor: verdict === 'good' ? T.success : T.border, color: T.success }}><ThumbsUp size={13} aria-hidden /> Good</button>
      <button type="button" aria-pressed={verdict === 'bad'} onClick={() => setVerdict('bad')} className={BTN} style={{ borderColor: verdict === 'bad' ? T.danger : T.border, color: T.danger }}><ThumbsDown size={13} aria-hidden /> Bad</button>
      {verdict && (<>
        <input value={reason} onChange={(ev) => setReason(ev.target.value)} maxLength={1000} placeholder={verdict === 'bad' ? 'Why is it bad? (needed)' : 'Why? (optional)'}
          aria-label="Reason" className={`${INPUT} min-w-[220px] flex-1 py-1`} style={{ borderColor: T.border }} />
        <button type="submit" disabled={busy || (verdict === 'bad' && !reason.trim())} className={PRIMARY} style={{ background: T.base }}>{busy ? 'Saving…' : 'Save'}</button>
      </>)}
      {err && <span role="alert" style={{ color: T.danger }}>{err}</span>}
    </form>
  );
}

/** Model maths markup read as plain text: \( 12,000 \) -> 12,000, \frac{a}{b} -> a/b, \times -> ×. */
const plainMath = (t: string) => t
  .replace(/\\[()[\]]/g, '')
  .replace(/\\frac\{([^{}]*)\}\{([^{}]*)\}/g, '($1)/($2)')
  .replace(/\\(?:text|mathrm|mathbf)\{([^{}]*)\}/g, '$1')
  .replace(/\\times/g, '×').replace(/\\cdot/g, '·').replace(/\\div/g, '÷').replace(/\\approx/g, '≈')
  .replace(/\\leq?/g, '≤').replace(/\\geq?/g, '≥').replace(/\\%/g, '%').replace(/\\,/g, ' ');

/** One chat bubble. AI answers are drawn as Markdown (bold, lists, tables); folded, it shows the first lines and fades out. */
function Bubble({ who, text, full, tone }: { who: ReactNode; text: string; full: boolean; tone: 'person' | 'ai' | 'error' }) {
  const style = tone === 'person' ? { background: T.soft, borderColor: '#C9D9E8' } : tone === 'error' ? { background: '#FEF2F2', borderColor: '#FECACA' } : { background: '#fff', borderColor: T.border };
  const fill = (style as { background: string }).background;
  return (
    <div className="flex flex-col gap-1">
      <span className="flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{who}</span>
      <div className={`relative rounded-xl border px-3 py-2 text-[12.5px] leading-relaxed ${full ? '' : 'max-h-[7.5rem] overflow-hidden'}`}
        style={{ ...style, color: tone === 'error' ? T.danger : T.text, overflowWrap: 'anywhere' }}>
        {tone === 'ai'
          ? <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD}>{plainMath(text)}</ReactMarkdown>
          : <div className="whitespace-pre-wrap">{text}</div>}
        {!full && <div aria-hidden className="pointer-events-none absolute inset-x-0 bottom-0 h-8 rounded-b-xl" style={{ background: `linear-gradient(to bottom, transparent, ${fill})` }} />}
      </div>
    </div>
  );
}

/** One question and its answer as a chat, its scores beside it, and (failed answers) the review bar. */
export function Item({ e, r, canEdit, onReviewed, inConversation = false }: {
  e: ExperimentFull; r: Result; canEdit: boolean; onReviewed: () => void;
  /** shown under its conversation's header: numbered within it, without repeating where it came from */
  inConversation?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const real = !!e.data_source;
  const href = originHref(r.origin);
  const o = r.origin;
  const hidden = r.content_status === 'restricted';
  return (
    <li className="grid items-start gap-3 rounded-xl border bg-white p-3 lg:grid-cols-[minmax(0,1fr)_340px]" style={{ borderColor: r.passed === false ? '#FCA5A5' : T.border }} data-ai-eval-item={r.idx}>
      <div className="flex min-w-0 flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2 text-[11.5px]" style={{ color: T.muted }}>
          <b style={{ color: T.text }}>{inConversation ? `Prompt ${r.seq ?? r.idx + 1}` : `#${r.idx + 1}`}</b>
          {r.passed == null ? <Chip ink={T.muted} bg={T.subtle}>{r.status === 'error' ? 'Not answered' : 'Not scored'}</Chip>
            : r.passed ? <Chip ink={T.success} bg="#ECFDF5">Passed</Chip> : <Chip ink={T.danger} bg="#FDECEC">Failed</Chip>}
          {real && o && (inConversation ? [o.model, o.at && when(o.at)]
            : o.key ? [o.key && `key ${o.key}`, o.person && `user ${o.person}`, o.app && `app ${o.app}`, o.model, o.at && when(o.at)]
              : [o.app, o.host && `PC ${o.host}`, o.person, o.model, o.at && when(o.at)]).filter(Boolean).map((x) => <span key={String(x)}>{x}</span>)}
          {!real && r.category && <span>{r.category}</span>}
          {href && !inConversation && <Link href={href} className={`inline-flex items-center gap-1 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }} data-ai-eval-origin="">
            {o?.session_id ? 'Open the conversation' : 'Open the gateway request'} <ExternalLink size={11} aria-hidden /></Link>}
        </div>
        {hidden ? (
          <p className="m-0 flex items-start gap-2 rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: T.border, background: T.subtle, color: T.ink2 }}>
            <Lock size={13} className="mt-[1px] shrink-0" aria-hidden /> The prompt and reply are real text from your apps; reading it needs the admin:settings:edit permission. The scores are shown.
          </p>
        ) : (<>
          <Bubble who={<><User size={12} aria-hidden />{real ? (o?.person ?? 'Person') : 'Question'}</>} text={r.input ?? ''} full={open} tone="person" />
          {r.expected_output && <Bubble who="Expected answer" text={r.expected_output} full={open} tone="person" />}
          {r.status === 'error' ? <Bubble who="Error" text={r.error ?? 'No answer'} full tone="error" />
            : <Bubble who={<><Bot size={12} aria-hidden />AI answer{o?.model || (!real && e.target.model) ? ` · ${o?.model ?? e.target.model}` : ''}</>} text={r.output ?? ''} full={open} tone="ai" />}
          {r.finish_reason === 'length' && <p className="m-0 text-[11.5px]" style={{ color: T.warning }}>The answer was cut off at the length limit.</p>}
          {open && <GuardChips g={r.guardrails} />}
        </>)}
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className={`inline-flex items-center gap-1 self-start text-[12px] font-semibold ${focusRing}`} style={{ color: T.base }}>
          {open ? <><ChevronUp size={13} aria-hidden /> Show less</> : <><ChevronDown size={13} aria-hidden /> Show everything</>}
        </button>
        {(r.passed === false || r.review) && <ReviewBar e={e} r={r} canEdit={canEdit} onSaved={onReviewed} />}
      </div>
      <ul className="m-0 flex list-none flex-col gap-1.5 p-0" aria-label="Scores">
        {e.scorers.map((s) => {
          const m = r.metrics[s.key];
          return (
            <li key={s.key} className="rounded-md border px-2.5 py-1.5 text-[12px]" style={{ borderColor: T.border, background: m?.status === 'scored' && !m.passed ? '#FEF6F6' : undefined }}>
              <div className="flex items-center justify-between gap-2">
                <b style={{ color: T.text }}>{s.name}</b>
                <span className="flex items-center gap-2 tabular-nums">
                  <span className="text-[11px]" style={{ color: T.muted }}>pass mark {mark(s)}</span>
                  {!m ? <span style={{ color: T.faint }}>—</span>
                    : m.status === 'error' ? <Chip ink={T.danger} bg="#FDECEC">not scored</Chip>
                      : m.status === 'n/a' ? <span className="text-[11px]" style={{ color: T.faint }}>n/a</span>
                        : <span className="font-semibold" style={{ color: m.passed ? T.success : T.danger }}>{shown(m)} {m.passed ? 'pass' : 'fail'}</span>}
                </span>
              </div>
              {m?.status === 'scored' && m.reason && (open || !m.passed) && <p className={`m-0 mt-0.5 ${open ? '' : 'line-clamp-2'}`} style={{ color: T.ink2 }}>{m.reason}</p>}
              {m?.status === 'error' && <p className="m-0 mt-0.5" style={{ color: T.danger }}>{m.error}</p>}
              {m?.status === 'n/a' && open && <p className="m-0 mt-0.5" style={{ color: T.muted }}>Needs reference text; this question has none.</p>}
            </li>
          );
        })}
      </ul>
    </li>
  );
}
