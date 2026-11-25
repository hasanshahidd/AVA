"use client";

// Public CSAT page the "Share feedback" email links to: /ticket-feedback/new?key=<uuid>&t=<tenant>.
// No login — the ticket's random uuid key is the credential (backend: mail.py /email/feedback);
// `t` only tells the API which workspace the key belongs to.
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { CheckCircle2, Loader2, Star } from "lucide-react";

const LABELS = ["Very poor", "Poor", "Okay", "Good", "Excellent"];

type State =
  | { kind: "loading" }
  | { kind: "invalid" }
  | { kind: "rated"; subject?: string }
  | { kind: "ready"; name: string; subject: string }
  | { kind: "done"; name: string };

function FeedbackForm() {
  const params = useSearchParams();
  const key = params.get("key") || "";
  const tenant = params.get("t") || "";
  const headers: Record<string, string> = { "Content-Type": "application/json", ...(tenant ? { "X-Tenant-Slug": tenant } : {}) };
  const [state, setState] = useState<State>({ kind: "loading" });
  const [stars, setStars] = useState(0);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!key) { setState({ kind: "invalid" }); return; }
    fetch(`/api/helpdesk/email/feedback?key=${encodeURIComponent(key)}`, { headers })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!d?.ticket) setState({ kind: "invalid" });
        else if (d.already_rated) setState({ kind: "rated", subject: d.ticket.subject });
        else setState({ kind: "ready", name: d.ticket.name, subject: d.ticket.subject });
      })
      .catch(() => setState({ kind: "invalid" }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, tenant]);

  const submit = async () => {
    if (state.kind !== "ready" || !stars) return;
    setBusy(true); setErr(null);
    try {
      const r = await fetch("/api/helpdesk/email/feedback", {
        method: "POST", headers,
        body: JSON.stringify({ key, rating: stars / 5, extra: comment.trim() || null }),
      });
      const d = r.ok ? await r.json() : null;
      if (d?.ok) setState({ kind: "done", name: state.name });
      else if (d?.error === "already submitted") setState({ kind: "rated", subject: state.subject });
      else setErr("Sorry — we couldn't save your feedback. Please try again.");
    } catch {
      setErr("Sorry — we couldn't save your feedback. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  if (state.kind === "loading") {
    return <p className="flex items-center justify-center gap-2 text-sm text-slate-500"><Loader2 size={16} className="animate-spin" /> Loading…</p>;
  }
  if (state.kind === "invalid") {
    return <p className="text-center text-sm text-slate-600">This feedback link is invalid or has expired.</p>;
  }
  if (state.kind === "rated" || state.kind === "done") {
    return (
      <div className="flex flex-col items-center gap-3 text-center">
        <CheckCircle2 size={34} className="text-emerald-600" />
        <h1 className="m-0 text-lg font-semibold text-slate-900">Thank you for your feedback</h1>
        <p className="m-0 text-sm text-slate-500">
          {state.kind === "done" ? `Your rating for ticket #${state.name} has been recorded.` : "This ticket has already been rated."}
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="m-0 text-lg font-semibold text-slate-900">How did we do?</h1>
        <p className="m-0 mt-1 text-sm text-slate-500">Ticket #{state.name} · {state.subject}</p>
      </div>
      <div role="radiogroup" aria-label="Rating" className="flex flex-wrap items-center gap-1">
        {LABELS.map((label, i) => {
          const n = i + 1;
          return (
            <button key={n} type="button" role="radio" aria-checked={stars === n} aria-label={`${n} of 5 — ${label}`}
              onClick={() => setStars(n)} className="rounded-md p-1 hover:bg-amber-50">
              <Star size={28} className={n <= stars ? "fill-amber-400 text-amber-400" : "text-slate-300"} />
            </button>
          );
        })}
        <span className="ml-1 basis-full text-sm text-slate-600 min-[420px]:basis-auto">{stars ? LABELS[stars - 1] : "Pick a rating"}</span>
      </div>
      <label className="flex flex-col gap-1.5 text-sm text-slate-700">
        Anything else? (optional)
        <textarea value={comment} onChange={(e) => setComment(e.target.value)} rows={3} maxLength={2000}
          className="rounded-lg border border-slate-200 p-2.5 text-sm focus:border-[#005B96] focus:outline-none" />
      </label>
      {err && <p className="m-0 text-sm text-rose-600">{err}</p>}
      <button type="button" onClick={submit} disabled={!stars || busy}
        className="inline-flex items-center justify-center gap-2 rounded-lg bg-[#005B96] px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
        {busy && <Loader2 size={15} className="animate-spin" />} Submit feedback
      </button>
    </div>
  );
}

export default function TicketFeedbackPage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-10">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <Suspense fallback={null}>
          <FeedbackForm />
        </Suspense>
      </div>
    </main>
  );
}
