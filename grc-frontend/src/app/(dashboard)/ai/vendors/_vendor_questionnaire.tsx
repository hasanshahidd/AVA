'use client';

/** The AI vendor questionnaire inside the vendor panel: one answer (and an optional note) per question, prefilled
 *  from the last assessment. Saving scores it on the server, sets the risk rating, records the review and sets the
 *  next review date. Private file. */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Failed, Loading, Segmented, dateOnly, errText, input, primary } from '@/components/ai/ui';
import { ANSWER, QK, RATING, getQuestions, assessVendor, type Answer, type VendorDetail } from './_vendors_api';

const OPTIONS = (Object.keys(ANSWER) as Answer[]).map((a) => ({ value: a, label: ANSWER[a] }));

export function Questionnaire({ v, canManage, onSaved }: { v: VendorDetail; canManage: boolean; onSaved: (d: VendorDetail) => void }) {
  const q = useQuery({ queryKey: QK.questions, queryFn: getQuestions, staleTime: Infinity });
  const [answers, setAnswers] = useState<VendorDetail['answers']>(v.answers);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  useEffect(() => { setAnswers(v.answers); }, [v.answers]);
  if (q.isLoading) return <Loading what="the questionnaire" />;
  if (q.isError) return <Failed message={errText(q.error, 'see')} onRetry={() => q.refetch()} />;
  const questions = q.data!;
  const answered = questions.filter((x) => answers[x.id]?.answer && answers[x.id].answer !== 'unknown').length;
  const set = (id: string, patch: { answer?: Answer; note?: string }) => {
    setDone(null);
    setAnswers((o) => ({ ...o, [id]: { ...o[id], answer: patch.answer ?? o[id]?.answer ?? 'unknown', ...(patch.note != null ? { note: patch.note } : {}) } }));
  };
  const save = async () => {
    setBusy(true); setErr(null);
    try {
      const d = await assessVendor(v.id, answers);
      onSaved(d);
      setDone(`Saved: ${d.risk_rating ? RATING[d.risk_rating] : 'not rated'} risk (${d.risk_score ?? '—'}/100). Next review ${dateOnly(d.review.next)}.`);
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <div className="flex flex-col gap-3" data-ai-vendor-questionnaire>
      <p className="text-[12px]" style={{ color: T.muted }}>
        {questions.length} questions about how {v.name} handles your data. Answers the vendor cannot confirm count as a risk;
        &quot;Partly&quot; counts half. Saving rates the vendor and sets the next review in {v.review.every_days} days.
      </p>
      <ol className="m-0 flex list-none flex-col gap-2 p-0">
        {questions.map((x, i) => {
          const a = answers[x.id];
          const bad = a?.answer && a.answer !== x.good && a.answer !== 'unknown';
          return (
            <li key={x.id} className="flex flex-col gap-1.5 rounded-lg border p-2.5" style={{ borderColor: bad ? '#FED7AA' : T.border }} data-question={x.id}>
              <div className="flex items-start justify-between gap-2">
                <span className="text-[12.5px]" style={{ color: T.text }}>
                  <span className="mr-1 font-semibold" style={{ color: T.muted }}>{i + 1}.</span>
                  <span className="mr-1.5 text-[11px] font-bold uppercase tracking-[.04em]" style={{ color: T.base }}>{x.area}</span>{x.text}
                </span>
                <span className="shrink-0 text-[11px]" style={{ color: T.muted }}>Good answer: {ANSWER[x.good]}</span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {canManage
                  ? <Segmented label={x.area} value={a?.answer ?? 'unknown'} options={OPTIONS} onChange={(ans) => set(x.id, { answer: ans })} />
                  : <span className="text-[12px] font-semibold" style={{ color: T.ink2 }}>{ANSWER[a?.answer ?? 'unknown']}</span>}
                {canManage ? (
                  <input value={a?.note ?? ''} maxLength={500} onChange={(e) => set(x.id, { note: e.target.value })} placeholder="Note or where this is stated (optional)"
                    aria-label={`Note: ${x.area}`} className={`${input} ${focusRing} min-w-[220px] flex-1 !py-1 text-[12px]`} style={{ borderColor: T.border }} />
                ) : a?.note ? <span className="text-[12px]" style={{ color: T.muted }}>{a.note}</span> : null}
              </div>
            </li>
          );
        })}
      </ol>
      {err && <p role="alert" className="text-[12.5px]" style={{ color: T.danger }}>{err}</p>}
      {canManage && (
        <div className="flex items-center justify-between gap-2">
          <span className="text-[12px]" style={{ color: T.muted }}>{answered} of {questions.length} answered</span>
          <span className="flex items-center gap-2">
            {done && <span role="status" className="text-[12px]" style={{ color: T.success }}>{done}</span>}
            <button type="button" onClick={save} disabled={busy} className={primary} style={{ background: T.base }} data-save-ai-questionnaire>Save and rate</button>
          </span>
        </div>
      )}
    </div>
  );
}
