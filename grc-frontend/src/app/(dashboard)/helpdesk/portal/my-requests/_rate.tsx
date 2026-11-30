"use client";

/**
 * "Rate this request" (rd-forms): 1–5 stars + an optional comment on the requester's own resolved request.
 * One star per enabled feedback option (Settings → Feedback options: their order and words); the server takes the
 * same 0.2–1.0 scale as the emailed CSAT link (POST /helpdesk/portal/requests/{id}/feedback; re-rating overwrites,
 * a low rating opens the follow-up). Agents see it on the ticket. Private file: not a route.
 */
import { useEffect, useState } from "react";
import { Star } from "lucide-react";
import { useHd } from "../../_ui";
import { Btn, FormError, Textarea, hdCall } from "../../_admin";

type Opt = { rating: number; label: string };
// used only when a tenant has no enabled options: the scale the email link uses
const DEFAULT_OPTS: Opt[] = [
  { rating: 0.2, label: "Very poor" }, { rating: 0.4, label: "Poor" }, { rating: 0.6, label: "Okay" },
  { rating: 0.8, label: "Good" }, { rating: 1, label: "Excellent" },
];

/** A ticket the requester may rate: finished as resolved, never cancelled or rejected. */
export const canRate = (t: any) => t?.can_rate ?? (/resolved|closed/i.test(t?.status || "") && !t?.cancelled_on
  && t?.resolution_code !== "Cancelled by requester");

export function useRatingScale(): Opt[] {
  const { data } = useHd<{ options: Opt[] }>("/helpdesk/portal/feedback-options");
  const opts = data?.options || [];
  return opts.length ? opts : DEFAULT_OPTS;
}

/** Index of the option nearest a stored rating (-1: not rated). */
export const starIndex = (opts: Opt[], rating?: number | null) => rating == null ? -1
  : opts.reduce((best, o, i) => (Math.abs(o.rating - rating) < Math.abs(opts[best].rating - rating) ? i : best), 0);

export function Stars({ opts, value, onPick, size = 22 }: { opts: Opt[]; value: number; onPick?: (i: number) => void; size?: number }) {
  const [hover, setHover] = useState(-1);
  const lit = hover >= 0 ? hover : value;
  return (
    <span className="inline-flex items-center gap-0.5" onMouseLeave={() => setHover(-1)} role={onPick ? "radiogroup" : "img"}
      aria-label={onPick ? "Your rating" : value >= 0 ? `Rated ${opts[value]?.label}` : "Not rated"}>
      {opts.map((o, i) => {
        const star = <Star size={size} className={i <= lit ? "fill-amber-400 text-amber-400" : "text-slate-300"} />;
        return onPick ? (
          <button key={o.rating} type="button" role="radio" aria-checked={i === value} title={o.label} aria-label={o.label}
            onMouseEnter={() => setHover(i)} onFocus={() => setHover(i)} onBlur={() => setHover(-1)} onClick={() => onPick(i)}
            className="rounded p-0.5 hover:scale-110 focus:outline-none focus-visible:ring-2 focus-visible:ring-[#005B96]/40">{star}</button>
        ) : <span key={o.rating} title={o.label}>{star}</span>;
      })}
    </span>
  );
}

export function RateCard({ id, rating, comment, onDone }: { id: string; rating: number | null; comment?: string | null; onDone: () => void }) {
  const opts = useRatingScale();
  const [editing, setEditing] = useState(rating == null);
  const [picked, setPicked] = useState(starIndex(opts, rating));
  const [text, setText] = useState(comment || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const saved = starIndex(opts, rating);
  // "Rate" in My requests links here with #rate: the card mounts after the request loads, so scroll then
  useEffect(() => { if (window.location.hash === "#rate") document.getElementById("rate")?.scrollIntoView({ block: "center" }); }, []);

  const submit = async () => {
    if (picked < 0) return setErr("Pick from 1 to 5 stars first.");
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/portal/requests/${encodeURIComponent(id)}/feedback`,
      { rating: opts[picked].rating, comment: text.trim() || undefined });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "We couldn't save your rating. Please try again.");
    setEditing(false); onDone();
  };

  return (
    <div id="rate" className="scroll-mt-4 rounded-2xl border border-amber-200 bg-white">
      <div className="flex items-center justify-between gap-3 border-b border-[#EEF1F5] px-5 py-3">
        <div>
          <h2 className="m-0 text-[14px] font-semibold text-[#0F172A]">Rate this request</h2>
          <p className="m-0 mt-0.5 text-[12px] text-[#64748B]">Tell the team how we did. Only the support team sees it.</p>
        </div>
        {!editing && <Btn variant="subtle" onClick={() => { setPicked(saved); setEditing(true); }}>Change rating</Btn>}
      </div>
      <div className="flex flex-col gap-3 px-5 py-4">
        {!editing ? (
          <div className="flex flex-wrap items-center gap-2 text-[13px] text-[#334155]">
            <Stars opts={opts} value={saved} />
            <span className="font-medium">{opts[saved]?.label}</span>
            <span className="text-[#64748B]">· thanks for your feedback.</span>
            {comment && <p className="m-0 w-full text-[12.5px] text-[#64748B]">“{comment}”</p>}
          </div>
        ) : (
          <>
            <FormError msg={err} />
            <div className="flex flex-wrap items-center gap-3">
              <Stars opts={opts} value={picked} onPick={(i) => { setPicked(i); setErr(null); }} size={26} />
              <span className="text-[13px] font-medium text-[#334155]">{picked >= 0 ? opts[picked].label : "Pick a rating"}</span>
            </div>
            <Textarea value={text} maxLength={2000} rows={2} onChange={(e) => setText(e.target.value)} aria-label="Comment"
              placeholder="Anything we did well, or could do better? (optional)" />
            <div className="flex justify-end gap-2">
              {rating != null && <Btn onClick={() => { setEditing(false); setErr(null); }} disabled={busy}>Cancel</Btn>}
              <Btn variant="primary" busy={busy} disabled={picked < 0} onClick={submit}>{rating != null ? "Save rating" : "Send rating"}</Btn>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
