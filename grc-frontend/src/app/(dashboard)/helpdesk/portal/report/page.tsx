"use client";

/**
 * Requester portal — "Report an issue".
 *
 * Friendly, jargon-free request form for normal employees (not the agent
 * console). Submits POST /helpdesk/portal/requests; the backend defaults the
 * ITIL process and derives priority, so we only collect subject + details + a
 * plain "how urgent" hint. On success we bounce to My Requests.
 */
import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { MessageSquareText, CheckCircle2, BookOpen, FileText } from "lucide-react";
import { PageHeader, useHd } from "../../_ui";
import { Field, Input, Textarea, Select, Btn, FormError, hdCall } from "../../_admin";
import { AssetPicker, type PickedAsset } from "../_asset_picker";
import { EvidencePicker, uploadTicketEvidence, evidenceFailureText } from "../../_evidence";
import { LocationSelect } from "../../_location";
import { HowThisWorks } from "../../_how";
import { AiSuggest } from "../../_ai_assist";
import { useAiKbSuggestions } from "../_kb_suggest";
import { SimilarResolved } from "../_ai_search";
import { PriorityHint } from "../../_priority_hint";
import { RichEditor } from "@/components/editor/RichEditor";

const URGENCY = [
  { value: "low", label: "Whenever — it's not blocking me" },
  { value: "medium", label: "Soon — it's slowing me down" },
  { value: "high", label: "Right away — I can't work until it's fixed" },
];

const hiddenRe = /draft|archiv/i;
// Deflection: suggest published articles whose title shares a 4+ char word with
// the subject, best overlap first. Mirrors the request wizard's ranking.
function suggestArticles(subject: string, articles: any[]): any[] {
  const words = subject.toLowerCase().match(/[a-z0-9]{4,}/g) || [];
  if (!words.length) return [];
  return articles
    .filter((a) => !hiddenRe.test(a.status || ""))
    .map((a) => {
      const title = (a.title || "").toLowerCase();
      return { a, score: words.filter((w) => title.includes(w)).length };
    })
    .filter((x) => x.score > 0)
    .sort((x, y) => y.score - x.score)
    .slice(0, 3)
    .map((x) => x.a);
}

export default function ReportIssue() {
  const router = useRouter();
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const [urgency, setUrgency] = useState("medium");
  const [categoryId, setCategoryId] = useState("");
  const [asset, setAsset] = useState<PickedAsset | null>(null);
  const [locationId, setLocationId] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [doneId, setDoneId] = useState<string | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [attachNote, setAttachNote] = useState<string | null>(null);

  const kb = useHd<{ articles: any[] }>("/helpdesk/portal/kb");
  const cats = useHd<{ categories: { id: number; name: string }[] }>("/helpdesk/portal/incident-categories");
  // the catch-all "Other" category IS the "Not sure / other" choice: one entry, not two
  const catList = cats.data?.categories || [];
  const other = catList.find((c) => c.name.trim().toLowerCase() === "other");
  const otherId = other ? String(other.id) : "";
  const pickedCategory = categoryId || otherId;
  const keywordSuggestions = useMemo(
    () => suggestArticles(subject, Array.isArray(kb.data?.articles) ? kb.data!.articles : []),
    [subject, kb.data],
  );
  const suggestions = useAiKbSuggestions(`${subject} ${description}`, keywordSuggestions); // ai-kb: AI-ranked, keyword fallback

  const submit = async () => {
    if (!subject.trim()) { setErr("Please give your issue a short title."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/portal/requests", {
      subject: subject.trim(),
      description: description.trim() || null,
      urgency,
      // Give the priority matrix an impact (end users don't rate impact, so we
      // mirror urgency) so reported incidents get a real priority, and tag a
      // category so they don't land uncategorised.
      impact: urgency,
      request_category: "Incident",
      ...(pickedCategory ? { incident_category_id: Number(pickedCategory) } : {}),
      ...(asset ? { ci_id: asset.id } : {}),
      ...(locationId ? { location_id: Number(locationId) } : {}),
    });
    if (!r.ok || !r.data?.name) { setBusy(false); setErr(r.error || "Sorry — we couldn't submit that. Please try again."); return; }
    const name = String(r.data.name);
    const failed = files.length ? await uploadTicketEvidence(name, files) : [];
    setBusy(false);
    setAttachNote(failed.length ? evidenceFailureText(name, failed) : null);
    setDoneId(name);
  };

  if (doneId) {
    return (
      <div className="mx-auto flex max-w-lg flex-col items-center gap-4 py-20 text-center">
        <div className="grid h-14 w-14 place-items-center rounded-full bg-emerald-50 text-emerald-600">
          <CheckCircle2 size={30} />
        </div>
        <h1 className="text-xl font-semibold text-[#0F172A]">Thanks — we've got it!</h1>
        <p className="text-sm text-[#64748B]">
          Your request <span className="font-mono font-semibold text-[#005B96]">#{doneId}</span> is with our team.
          You can follow its progress and reply from My Requests.
        </p>
        {attachNote && (
          <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">{attachNote}</p>
        )}
        <div className="flex items-center gap-2">
          <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(doneId)}`}>
            <Btn variant="primary">View my request</Btn>
          </Link>
          <Btn variant="ghost" onClick={() => { setDoneId(null); setSubject(""); setDescription(""); setUrgency("medium"); setCategoryId(""); setAsset(null); setFiles([]); setAttachNote(null); }}>
            Report another
          </Btn>
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto flex max-w-2xl flex-col gap-5 text-[#0F172A]">
      <PageHeader
        icon={MessageSquareText}
        title="Report an issue"
        subtitle="Tell us what's wrong and we'll get it sorted."
      />

      <HowThisWorks>
        Use this page when something you use for work is broken or not behaving as it should. Start with a short title:
        if we have a help article that matches, we show it straight away, and it may fix things faster. If one of your own
        earlier requests or a known issue was fixed the same way, we show how (never anyone else&apos;s requests). Everything below
        the title is optional, but details, a screenshot and where you are help us fix it sooner. When you press Submit
        request, it goes to the support team and you get a request number. Follow it, read our replies and answer us from
        My Requests.
      </HowThisWorks>

      <div className="rounded-2xl border border-[#EEF1F5] bg-white p-5">
        <FormError msg={err} />
        <div className="flex flex-col gap-4">
          <Field label="What's the problem?" required hint="A short title, e.g. “Can't log in to email”.">
            <Input value={subject} onChange={(e) => setSubject(e.target.value)} placeholder="Short summary" autoFocus />
          </Field>
          {suggestions.length > 0 && (
            <div className="rounded-xl border border-[#BAE0F3] bg-[#F0F8FD] p-4">
              <div className="mb-2 inline-flex items-center gap-1.5 text-xs font-semibold text-[#005B96]">
                <BookOpen size={14} /> These help articles might fix it faster
              </div>
              <ul className="flex flex-col gap-1.5">
                {suggestions.map((a) => (
                  <li key={a.name}>
                    <Link
                      href={`/helpdesk/portal/kb/${encodeURIComponent(a.name)}`}
                      className="inline-flex items-center gap-2 text-sm text-[#0F172A] hover:text-[#005B96] hover:underline"
                    >
                      <FileText size={14} className="shrink-0 text-[#005B96]" />
                      {a.title || a.name}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <SimilarResolved text={`${subject} ${description.replace(/<[^>]+>/g, " ")}`} />
          <Field label="Tell us more" hint="What happened, when it started, anything you've already tried.">
            <RichEditor value={description} onChange={setDescription} placeholder="Describe the issue…" compact />
          </Field>
          <AiSuggest form="portal_report" plain text={{ subject, description }} fields={{ subject: [subject, setSubject], category: [categoryId, setCategoryId], urgency: [urgency, setUrgency] }} />
          <Field label="Screenshots" hint="Optional — a screenshot of the error helps us fix it faster.">
            <EvidencePicker files={files} onChange={setFiles} disabled={busy} />
          </Field>
          <Field label="What's it about?" hint="Optional — pick the area so we can route it faster.">
            <Select value={pickedCategory} onChange={(e) => setCategoryId(e.target.value)}>
              <option value={otherId}>Not sure / other</option>
              {catList.filter((c) => c !== other).map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </Select>
          </Field>
          <Field label="How urgent is this?">
            <Select value={urgency} onChange={(e) => setUrgency(e.target.value)}>
              {URGENCY.map((u) => <option key={u.value} value={u.value}>{u.label}</option>)}
            </Select>
            <PriorityHint impact={urgency} urgency={urgency} process="incident" />
          </Field>
          <Field label="Which asset is this about?" hint="Optional — if it's a specific device or system, link it so we have the details.">
            <AssetPicker value={asset} onChange={setAsset} />
          </Field>
          <Field label="Where are you?" hint="Optional — site, building and floor, so someone can find you."><LocationSelect value={locationId} onChange={setLocationId} /></Field>
          <div className="flex items-center justify-end gap-2 pt-1">
            <Link href="/helpdesk/portal/my-requests"><Btn variant="ghost">Cancel</Btn></Link>
            <Btn variant="primary" onClick={submit} busy={busy}>Submit request</Btn>
          </div>
        </div>
      </div>
    </div>
  );
}
