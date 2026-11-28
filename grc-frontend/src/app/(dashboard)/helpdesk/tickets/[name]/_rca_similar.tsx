"use client";

/** The learning memory on the ticket (port of Avacom incident-memory ui/similar-incidents.tsx, playbook-view.tsx,
 *  resolution-field.tsx, resolve-dialog.tsx): the similar past tickets and their playbooks, and on a resolved
 *  ticket what people recorded about its resolution (the confirmed cause, whether the RCA was right, what fixed it). */
import { useEffect, useState } from "react";
import Link from "next/link";
import { Btn, Field, FormError, Modal, Select, Textarea, hdCall } from "../../_admin";
import { useHd, utcDate } from "../../_ui";
import type { EpisodeFix, Playbook, PlaybookItem, RcaVerdict, ResolutionAnswer, ResolutionIn, ResolvedBy, SimilarAnswer, SimilarIncident } from "./_rca_types";
import { Block, CARD, Callout, Pill, TONE, rcaBase } from "./_rca_parts";

const VERDICT: Record<string, [string, string]> = {
  right: ["its RCA was right", TONE.green], partly: ["its RCA was partly right", TONE.amber], wrong: ["its RCA was wrong", TONE.red],
};
const DID_NOT_HELP: Record<string, string> = { did_not_help: "ran but did not resolve it", failed: "failed", stopped: "was stopped" };
const steps = (fix: EpisodeFix) => fix.steps.map((s) => s.action).filter(Boolean).join(" → ");
const day = (v: string | null) => { const d = utcDate(v); return isNaN(d.getTime()) ? "" : d.toLocaleDateString(); };

function Item({ item }: { item: SimilarIncident }) {
  const verdict = item.rca_verdict ? VERDICT[item.rca_verdict] : null;
  const worked = item.fixes.filter((f) => f.outcome === "worked");
  const ran = item.fixes.filter((f) => f.outcome === "ran");
  const failed = item.fixes.filter((f) => f.outcome in DID_NOT_HELP);
  return (
    <li className="flex flex-col gap-1.5 py-3 text-[13px] text-slate-600 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-2">
        <Link href={`/helpdesk/tickets/${encodeURIComponent(item.incident_id)}`} className="font-medium text-[var(--color-base)] hover:underline">
          #{item.incident_id} {item.name || "Unnamed ticket"}
        </Link>
        {item.resolved_at && <span className="text-[12px] text-slate-400">resolved {day(item.resolved_at)}</span>}
        {item.problem_shape && item.problem_shape !== "unclassified" && <Pill cls={TONE.gray}>{item.problem_shape}</Pill>}
        {verdict && <Pill cls={verdict[1]}>{verdict[0]}</Pill>}
      </div>
      <p className="text-[12px] text-slate-400">Similar: {item.similarity.reasons.join("; ") || "by its text"}</p>
      {(item.cause_label || item.note) && <p><span className="font-medium text-slate-700">Confirmed cause: </span>{item.cause_label || "not given"}{item.note ? ` (${item.note})` : ""}</p>}
      {item.rca_verdict === "wrong" && item.rca_cause && <Callout tone="red" title="Its RCA blamed the wrong cause">{item.rca_cause}</Callout>}
      {worked.map((f) => <p key={f.fix_id}><span className="font-medium text-emerald-700">Fix that worked: </span>{steps(f)}</p>)}
      {item.resolved_by === "manual" && <p className="font-medium text-slate-700">Resolved by hand</p>}
      {item.resolved_by === "self" && <p className="font-medium text-slate-700">It recovered by itself</p>}
      {ran.map((f) => <p key={f.fix_id}><span className="font-medium text-slate-700">Fix that ran (not confirmed as the fix): </span>{steps(f)}</p>)}
      {failed.map((f) => (
        <p key={f.fix_id}><span className="font-medium text-rose-700">Did not help ({DID_NOT_HELP[f.outcome]}{f.failed_step ? ` at step ${f.failed_step}` : ""}): </span>{steps(f)}</p>
      ))}
      {!item.episode_id && <p className="text-[12px] text-slate-400">Resolved before the memory existed: nothing was recorded about it.</p>}
    </li>
  );
}

function Items({ title, items, counted }: { title: string; items: PlaybookItem[]; counted?: boolean }) {
  if (!items?.length) return null;
  const List = counted ? "ol" : "ul";
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{title}</span>
      <List className={`${counted ? "list-decimal" : "list-disc"} pl-5 text-[13px] text-slate-600`}>
        {items.map((it, i) => (
          <li key={i}>{it.text}
            {counted && it.tried ? <span className="ml-1 text-[12px] text-slate-400">(worked {it.worked ?? 0} of {it.tried})</span> : null}
            {it.episodes.length > 0 && <span className="ml-1 text-[12px] text-slate-400">{it.episodes.join(" ")}</span>}
          </li>
        ))}
      </List>
    </div>
  );
}

/** A playbook: what the past tickets of one kind of problem or cause teach together. */
export function PlaybookView({ playbook: p }: { playbook: Playbook }) {
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-slate-200 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[13px] font-semibold text-slate-800">{p.title}</span>
        <Pill cls={TONE.gray}>{p.kind === "shape" ? "kind of problem" : "cause"}: {p.key}</Pill>
        <Pill cls={p.edited ? TONE.blue : TONE.gray}>{p.edited ? `edited by ${p.edited_by}` : p.written_by === "ai" ? "drafted by the AI from the episodes" : "counted from the episodes"}</Pill>
        {p.stale && <Pill cls={TONE.amber}>{p.edited ? "new episodes since this edit" : "episodes changed since it was drafted"}</Pill>}
      </div>
      {p.body.summary && <p className="text-[13px] text-slate-600">{p.body.summary}</p>}
      <Items title="Steps that worked" items={p.body.steps} counted />
      <Items title="Common causes" items={p.body.common_causes} />
      <Items title="What did not help" items={p.body.anti_patterns} />
    </div>
  );
}

/** The past tickets most like this one: what their cause was, what fixed them, whether their RCA was right. */
export function SimilarIncidents({ name }: { name: string }) {
  const { data } = useHd<SimilarAnswer>(`${rcaBase(name)}/similar`);
  if (!data) return null;
  return (
    <Block title="Similar past tickets">
      <div className={`${CARD} flex flex-col gap-3 p-4`}>
        {data.items.length === 0
          ? <p className="text-[13px] text-slate-400">No resolved ticket in the memory looks like this one yet.</p>
          : <ul className="divide-y divide-slate-100">{data.items.map((it) => <Item key={it.incident_id} item={it} />)}</ul>}
        {data.playbooks.map((p) => <PlaybookView key={p.id} playbook={p} />)}
      </div>
    </Block>
  );
}

const EMPTY: ResolutionIn = { cause_category: null, note: null, rca_verdict: null, resolved_by: null, fix_id: null };
const VERDICT_LABELS: Record<RcaVerdict, string> = { right: "Right", partly: "Partly right", wrong: "Wrong" };
const VERDICTS_SAID: Record<string, string> = { right: "right", partly: "partly right", wrong: "wrong" };
const RESOLVED_SAID: Record<string, string> = { fix: "its fix", manual: "something done by hand", self: "it recovered by itself" };
const FORGOTTEN = "An administrator took this ticket out of the memory: RCAs and agents no longer see it.";
/** "fix:<id>", "manual" or "self": one select for what resolved the ticket. */
const resolvedValue = (v: ResolutionIn) => (v.resolved_by === "fix" && v.fix_id ? `fix:${v.fix_id}` : v.resolved_by && v.resolved_by !== "fix" ? v.resolved_by : "");

function ResolveDialog({ name, data, onClose, onDone }: { name: string; data: ResolutionAnswer; onClose: () => void; onDone: () => void }) {
  const [values, setValues] = useState<ResolutionIn>(EMPTY);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const r = data.resolution;
    setValues(r ? { cause_category: r.cause_category, note: r.note, rca_verdict: r.rca_verdict, resolved_by: r.resolved_by, fix_id: r.fix_id } : EMPTY);
  }, [data]); // filled once per opening: the dialog is mounted only while open
  const set = (c: Partial<ResolutionIn>) => setValues((cur) => ({ ...cur, ...c }));
  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("put", `${rcaBase(name)}/resolution`, { ...values, note: values.note?.trim() || null });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "The resolution could not be saved."); return; }
    onDone(); onClose();
  };
  return (
    <Modal open onClose={onClose} title="What resolved it" subtitle="Optional: what you record here teaches the next root cause analyses. You can change it later."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-4">
        <Field label="Confirmed cause">
          <Select value={values.cause_category ?? ""} onChange={(e) => set({ cause_category: e.target.value || null })}>
            <option value="">Not given</option>
            {data.options.causes.map((c) => <option key={c.key} value={c.key} title={c.description}>{c.label}</option>)}
          </Select>
        </Field>
        <fieldset className="flex flex-col gap-1">
          <legend className="mb-1 text-[11.5px] font-semibold text-[#475569]">Was the RCA right?</legend>
          <p className="mb-1 text-[12px] text-slate-400">{data.rca?.cause ? `It said: ${data.rca.cause}` : "This ticket has no RCA."}</p>
          <div className="flex gap-2" role="radiogroup" aria-label="Was the RCA right?">
            {(Object.keys(VERDICT_LABELS) as RcaVerdict[]).map((v) => (
              <Btn key={v} type="button" role="radio" aria-checked={values.rca_verdict === v} disabled={!data.rca}
                variant={values.rca_verdict === v ? "primary" : "ghost"} onClick={() => set({ rca_verdict: values.rca_verdict === v ? null : v })}>
                {VERDICT_LABELS[v]}
              </Btn>
            ))}
          </div>
        </fieldset>
        <Field label="What resolved it">
          <Select value={resolvedValue(values)} onChange={(e) => {
            const v = e.target.value;
            if (v.startsWith("fix:")) set({ resolved_by: "fix", fix_id: v.slice(4) });
            else set({ resolved_by: (v || null) as ResolvedBy | null, fix_id: null });
          }}>
            <option value="">Not sure</option>
            {data.fixes.map((f, i) => <option key={f.fix_id} value={`fix:${f.fix_id}`}>{`Fix ${i + 1} (${f.status}, ${f.steps} steps)${f.first_step ? `: ${f.first_step}` : ""}`}</option>)}
            <option value="manual">Something we did by hand</option>
            <option value="self">It recovered by itself</option>
          </Select>
        </Field>
        <Field label="Note">
          <Textarea placeholder="What the cause really was, or what you did by hand" maxLength={1000} rows={3}
            value={values.note ?? ""} onChange={(e) => set({ note: e.target.value })} />
        </Field>
      </div>
    </Modal>
  );
}

/** On a resolved ticket: what people recorded about its resolution, and a button to record or change it. */
export function ResolutionField({ name, canEdit }: { name: string; canEdit: boolean }) {
  const { data, reload } = useHd<ResolutionAnswer>(`${rcaBase(name)}/resolution`);
  const [editing, setEditing] = useState(false);
  if (!data || data.status !== "resolved") return null;
  const rec = data.resolution;
  const cause = data.options.causes.find((c) => c.key === rec?.cause_category)?.label;
  const parts = [
    cause ? `cause: ${cause}` : null,
    rec?.rca_verdict ? `the RCA was ${VERDICTS_SAID[rec.rca_verdict]}` : null,
    rec?.resolved_by ? `resolved by ${RESOLVED_SAID[rec.resolved_by]}` : null,
  ].filter(Boolean);
  return (
    <Block title="Resolution (learning memory)" action={canEdit ? <Btn variant="subtle" onClick={() => setEditing(true)}>{rec?.recorded_by ? "Change" : "Record what resolved it"}</Btn> : undefined}>
      <p className={`${CARD} px-4 py-3 text-[13px] text-slate-600`} title={rec?.forgotten ? FORGOTTEN : undefined}>
        {parts.length ? parts.join("; ") : "Nothing recorded yet."}{rec?.note ? `. ${rec.note}` : ""}{rec?.forgotten ? " (out of the memory)" : ""}
      </p>
      {editing && <ResolveDialog name={name} data={data} onClose={() => setEditing(false)} onDone={reload} />}
    </Block>
  );
}
