"use client";

/** The request's form answers on the requester's own request (r18). When a request arrived by email for an item
 *  with a form, the required answers are missing: the form asks for them here (POST .../answers, checked per type
 *  on the server). Otherwise the answers show read-only in the side column. Private file: not a route. */
import { useState } from "react";
import { ClipboardList } from "lucide-react";
import { Btn, hdCall } from "../../../_admin";
import { FormFields, answersFromBlock, answersPayload, missingQuestions, type RequestFormBlock } from "../../../_request_form";
import { fmtDate } from "../../../_dates";
import { SideCard } from "../../_portal_ui";

/** Main column: the missing answers, asked for. Nothing when none are missing or the request is finished. */
export function MissingAnswers({ base, block, done, onDone }: {
  base: string; block?: RequestFormBlock | null; done: boolean; onDone: (msg: string) => void;
}) {
  const [answers, setAnswers] = useState(() => (block ? answersFromBlock(block) : {}));
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!block || done || !block.missing.length) return null;

  const send = async () => {
    setTried(true);
    if (missingQuestions(block.questions, answers).length) { setErr("Answer the questions marked * to send them."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", `${base}/answers`, { answers: answersPayload(block.questions, answers) });
    setBusy(false);
    if (r.ok) onDone("Thanks: the team has your answers.");
    else setErr(r.error || "We couldn't send your answers. Try again.");
  };

  return (
    <section className="rounded-xl border border-amber-200 bg-white">
      <div className="flex items-center gap-1.5 border-b border-amber-100 bg-amber-50 px-4 py-2.5 text-amber-900">
        <ClipboardList size={14} />
        <h2 className="m-0 text-[13.5px] font-bold">A few details we still need</h2>
      </div>
      <div className="flex flex-col gap-4 p-4">
        <FormFields questions={block.questions} answers={answers} onChange={setAnswers} showErrors={tried} ci="portal" />
        {err && <p role="alert" className="m-0 text-[12.5px] font-medium text-rose-600">{err}</p>}
        <div className="flex justify-end"><Btn variant="primary" busy={busy} onClick={send}>Send answers</Btn></div>
      </div>
    </section>
  );
}

/** Side column: what the requester answered. */
export function YourAnswers({ block }: { block?: RequestFormBlock | null }) {
  const rows = (block?.rows || []).filter((r) => r.text != null);
  if (!rows.length || block?.missing.length) return null;
  return (
    <SideCard title="Your answers" icon={ClipboardList}>
      <dl className="m-0 flex flex-col gap-2.5">
        {rows.map((r) => (
          <div key={r.id} className="min-w-0">
            <dt className="text-[11px] font-semibold text-[#94A3B8]">{r.label}</dt>
            <dd className="m-0 whitespace-pre-wrap break-words text-[#0F172A]">{r.type === "date" ? fmtDate(r.text, r.text || "") : r.text}</dd>
          </div>
        ))}
      </dl>
    </SideCard>
  );
}
