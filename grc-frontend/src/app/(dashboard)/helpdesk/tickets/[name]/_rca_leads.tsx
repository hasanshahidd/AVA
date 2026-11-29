"use client";

/** What people tell the analysis (port of Avacom leads-section.tsx + model/hints.ts): the AI's verdict on each
 *  lead, the RCA's questions for the on-call with their answers, and the hints box. A lead is never evidence. */
import { useState } from "react";
import { Btn, FormError, Textarea, hdCall } from "../../_admin";
import { useHd } from "../../_ui";
import type { IncidentAnalysis, IncidentHint, LeadReview, OncallQuestion } from "./_rca_types";
import { MAX_HINT_CHARS } from "./_rca_types";
import { Block, Citations, ROW, Rows, TONE, rcaBase, utcDateTime, evidenceName } from "./_rca_parts";

const VERDICT = {
  confirmed: { label: "Confirmed by evidence", cls: TONE.green },
  contradicted: { label: "Contradicted by evidence", cls: TONE.red },
  unchecked: { label: "Not checked", cls: TONE.gray },
} as const;

/** The AI's verdict on each lead, with the evidence that decides it. */
export function LeadsSection({ reviews, labels }: { reviews: LeadReview[]; labels: Map<string, string> }) {
  if (!reviews.length) return null;
  return (
    <Block title="Leads from people"
      intro="What people told the analysis. A lead points where to look; only alerts, metric series or event logs confirm or contradict it, and it never counts as evidence for the cause.">
      <Rows>
        {reviews.map((r) => {
          const v = VERDICT[r.verdict] ?? VERDICT.unchecked;
          return (
            <li key={r.id} className={`${ROW} flex flex-col gap-1.5 text-[13px]`}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[11px] text-slate-400">{evidenceName(r.id)}</span>
                <span className={`rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold ${v.cls}`}>{v.label}</span>
                <span className="text-[12px] text-slate-400">{r.kind === "answer" ? "the on-call's answer" : "a hint"}{r.hypothesis ? ` · bears on ${r.hypothesis}` : ""}</span>
              </div>
              <p className="italic text-slate-700">“{r.lead}”</p>
              <p className="text-slate-500">{r.reason}{r.citations.length > 0 && <Citations claim={r} labels={labels} />}</p>
              {r.claimed_verdict && <p className="text-[12px] text-amber-700">The AI called it {r.claimed_verdict} without citing evidence, so it stays not checked.</p>}
            </li>
          );
        })}
      </Rows>
    </Block>
  );
}

/** The answer to one question of one analysis: by its id (the stored question text is masked, the RCA's is not). */
const answerTo = (hints: IncidentHint[], analysisId: string, q: OncallQuestion) =>
  hints.find((h) => h.analysis_id === analysisId && (h.question_id ? h.question_id === q.id : h.question === q.question));

function Answer({ question, onSave, busy }: { question: string; onSave: (text: string) => Promise<boolean>; busy: boolean }) {
  const [text, setText] = useState("");
  return (
    <div className="flex flex-col gap-1.5">
      <Textarea value={text} onChange={(e) => setText(e.target.value)} maxLength={MAX_HINT_CHARS} rows={2} className="!min-h-[60px]"
        placeholder="Your answer: it becomes a hint for the next analysis" aria-label={`Answer to: ${question}`} />
      <Btn className="self-start" disabled={busy || !text.trim()} onClick={async () => { if (await onSave(text.trim())) setText(""); }}>Save answer</Btn>
    </div>
  );
}

/** The RCA's questions for the on-call and the hints box, sharing one list of hints. */
export function LeadsInput({ name, analysis, mayWrite, onReanalyze, reanalyzing }: {
  name: string; analysis: IncidentAnalysis; mayWrite: boolean; onReanalyze: () => void; reanalyzing: boolean;
}) {
  const path = `${rcaBase(name)}/hints`;
  const { data, reload } = useHd<IncidentHint[]>(path);
  const hints = Array.isArray(data) ? data : [];
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [text, setText] = useState("");

  const add = async (body: { text: string; question?: string; question_id?: string; analysis_id?: string }) => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", path, body);
    setBusy(false);
    if (!r.ok) setErr(r.error || "Could not save it.");
    else reload();
    return r.ok;
  };
  const remove = async (id: string) => {
    setBusy(true); setErr(null);
    const r = await hdCall("delete", `${path}/${encodeURIComponent(id)}`);
    setBusy(false);
    if (!r.ok) setErr(r.error || "Could not remove the hint.");
    else reload();
  };

  const questions = analysis.report?.oncall_questions ?? [];
  const answered = questions.filter((q) => answerTo(hints, analysis.id, q));
  return (
    <>
      <FormError msg={err} />
      {questions.length > 0 && (
        <Block title="Questions for the on-call" intro="What only a person can tell. An answer becomes a hint: analyse again and the AI tests it against the evidence.">
          <Rows>
            {questions.map((q) => {
              const a = answerTo(hints, analysis.id, q);
              return (
                <li key={`${analysis.id}:${q.id}`} className={`${ROW} flex flex-col gap-1.5 text-[13px]`}>
                  <p className="font-medium text-slate-700">{q.question}</p>
                  {q.why && <p className="text-[12px] text-slate-400">{q.why}{q.hypothesis ? ` (${q.hypothesis})` : ""}</p>}
                  {a ? (
                    <p className="text-slate-700"><span className="text-slate-400">Answer: </span>{a.text}
                      <span className="ml-2 text-[12px] text-slate-400">{a.created_by}, {utcDateTime(a.created_at)} UTC</span></p>
                  ) : mayWrite ? (
                    <Answer question={q.question} busy={busy} onSave={(t) => add({ text: t, question: q.question, question_id: q.id, analysis_id: analysis.id })} />
                  ) : <p className="text-[12px] text-slate-400">Not answered yet.</p>}
                </li>
              );
            })}
          </Rows>
          {mayWrite && answered.length > 0 && (
            <Btn variant="primary" className="self-start" busy={reanalyzing} onClick={onReanalyze}>Re-analyse with the answers</Btn>
          )}
        </Block>
      )}

      {(mayWrite || hints.length > 0) && (
        <Block title="Hints for the next analysis"
          intro="What you know that the evidence may not show: a change, a planned maintenance, a suspicion. The next analysis reads the newest ten as leads and tests them against the evidence; a hint is never evidence. Leave passwords, keys and other secrets out: a hint that holds one is refused.">
          {hints.length > 0 && (
            <Rows>
              {hints.map((h) => (
                <li key={h.id} className={`${ROW} flex flex-wrap items-start gap-x-3 gap-y-1 text-[13px]`}>
                  <span className="min-w-0 flex-1 text-slate-700">
                    {h.question && <span className="block text-[12px] text-slate-400">Answer to: {h.question}</span>}
                    {h.text}
                    <span className="block text-[12px] text-slate-400">{h.created_by}, {utcDateTime(h.created_at)} UTC</span>
                  </span>
                  {mayWrite && <Btn variant="subtle" disabled={busy} onClick={() => remove(h.id)} aria-label={`Remove the hint: ${h.text}`}>Remove</Btn>}
                </li>
              ))}
            </Rows>
          )}
          {mayWrite && (
            <div className="flex flex-col gap-1.5">
              <Textarea value={text} onChange={(e) => setText(e.target.value)} maxLength={MAX_HINT_CHARS} rows={2} className="!min-h-[60px]"
                placeholder="e.g. We patched the SAN firmware last night" aria-label="Hint" />
              <Btn className="self-start" disabled={busy || !text.trim()} onClick={async () => { if (await add({ text: text.trim() })) setText(""); }}>Add hint</Btn>
            </div>
          )}
        </Block>
      )}
    </>
  );
}
