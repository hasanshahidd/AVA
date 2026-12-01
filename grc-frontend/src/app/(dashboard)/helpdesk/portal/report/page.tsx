"use client";

/**
 * Requester portal — "Report an issue" (rd-portal redesign).
 *
 * Four plain questions: What's wrong? · Who is affected? · How urgent? · More details (optional). The
 * answers to "Who is affected?" (impact) and "How urgent?" (urgency) go through the tenant's real priority
 * matrix, and the page shows the priority and SLA the ticket will get (GET /helpdesk/priority-preview, the
 * same engine as create and Settings → Priority targets). Knowledge base first: a matching help article
 * shows before anything else and "This solved it" ends here without a ticket; the KB then the AI fill the
 * questions the requester hasn't answered (tagged, undoable). The draft is kept in this tab and restored.
 * Submits POST /helpdesk/portal/requests.
 */
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { CheckCircle2, ClipboardCheck, Info, ListChecks, MessageSquareText } from "lucide-react";
import { RichEditor } from "@/components/editor/RichEditor";
import { useHd } from "../../_ui";
import { Btn, FormError, Input, Select, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { EvidencePicker, evidenceFailureText, uploadTicketEvidence } from "../../_evidence";
import { LocationSelect, useLocations } from "../../_location";
import { useSessionDraft } from "../../_use_draft";
import { AssetPicker, type PickedAsset } from "../_asset_picker";
import { SimilarResolved } from "../_ai_search";
import { FillSummary, FillTagChip, FillWithAiButton, refineDetails, useAutoFill } from "../_ai_fill";
import { KbFirst, SolvedScreen, useKbMatches, type KbRef } from "../_kb_first";
import { KnownIssueMatch } from "../_known_issues"; // r18
import { AFFECTED, URGENCY, asLevel, choiceLabel, matrixInput, type Answer, type Level } from "../_priority";
import { ChoiceCards, DraftBanner, NextSteps, PortalPage, PriorityLine, Question, RequiredLegend, SideCard, showFirstInvalid } from "../_portal_ui";

const DRAFT_KEY = "portal-report";
const textOf = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ").trim();
type Draft = { subject: string; description: string; affected: string; urgency: string; categoryId: string; asset: PickedAsset | null; locationId: string };

export default function ReportIssue() {
  const hasLocations = useLocations().locations.length > 0;
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const [affected, setAffected] = useState<Answer>(""); // required: the requester answers it
  const [urgency, setUrgency] = useState<Level>("medium");
  const [categoryId, setCategoryId] = useState("");
  const [asset, setAsset] = useState<PickedAsset | null>(null);
  const [locationId, setLocationId] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<{ id: string; attachNote: string | null } | null>(null);
  const [solved, setSolved] = useState<KbRef | null>(null);

  const cats = useHd<{ categories: { id: number; name: string }[] }>("/helpdesk/portal/incident-categories");
  const catList = cats.data?.categories || [];
  const other = catList.find((c) => c.name.trim().toLowerCase() === "other");

  const draft = useSessionDraft<Draft>(DRAFT_KEY, !done,
    { subject, description, affected, urgency, categoryId, asset, locationId }, ["subject", "description"],
    (d) => {
      setSubject(d.subject || ""); setDescription(d.description || "");
      setAffected(asLevel(d.affected, "")); setUrgency(asLevel(d.urgency, "medium"));
      setCategoryId(d.categoryId || ""); setAsset(d.asset ?? null); setLocationId(d.locationId || "");
    });
  // "Report “…” as an issue" from the portal search carries its words (?subject=), unless a draft was restored
  useEffect(() => {
    const s = new URLSearchParams(window.location.search).get("subject");
    if (s && !draft.restored) setSubject((cur) => cur || s.slice(0, 140));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // qa5 B4: the AI reads the description as text and rewrites it like Request something (missing details as lines)
  const descText = textOf(description);
  const text = { subject, description: descText };

  const fill = useAutoFill({
    form: "portal_report", text, paused: draft.restored, // a restored draft is not new typing
    fields: {
      subject: { value: subject, set: setSubject },
      impact: { value: affected, set: (v) => setAffected(asLevel(v, "")) },
      urgency: { value: urgency, set: (v) => setUrgency(asLevel(v, "medium")) },
      category: { value: categoryId, set: setCategoryId },
      description: { value: description, set: setDescription, refine: (ai) => refineDetails(ai, description, descText) },
    },
  });

  // knowledge base first: the best article shows first and fills the area it is filed under
  const matches = useKbMatches(`${subject} ${textOf(description)}`);
  const top = matches[0];
  useEffect(() => {
    const c = top?.category && catList.find((x) => x.name.trim().toLowerCase() === top.category!.trim().toLowerCase());
    if (c) fill.fillFrom("kb", { category: { value: String(c.id), label: c.name, reason: `From “${top!.title}”` } });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [top?.name, catList.length]);

  const subjectError = !subject.trim() ? "Give it a short title so we know what it's about." : subject.trim().length < 4 ? "A few more words, please." : null;

  const reset = () => {
    draft.clear(); setSubject(""); setDescription(""); setAffected(""); setUrgency("medium"); setCategoryId("");
    setAsset(null); setLocationId(""); setFiles([]); setTried(false); setErr(null);
  };

  const submit = async () => {
    setTried(true);
    if (subjectError || !affected) { showFirstInvalid(); return; }
    setBusy(true); setErr(null);
    const picked = categoryId || (other ? String(other.id) : "");
    const r = await hdCall("post", "/helpdesk/portal/requests", {
      subject: subject.trim(),
      description: textOf(description) ? description : null,
      ...matrixInput(affected, urgency),
      request_category: "Incident",
      ...(picked ? { incident_category_id: Number(picked) } : {}),
      ...(asset ? { ci_id: asset.id } : {}),
      ...(locationId ? { location_id: Number(locationId) } : {}),
    });
    if (!r.ok || !r.data?.name) { setBusy(false); setErr("We couldn't send that just now. Your answers are kept: please try again."); return; }
    const id = String(r.data.name);
    const failed = files.length ? await uploadTicketEvidence(id, files) : [];
    setBusy(false);
    draft.clear();
    setDone({ id, attachNote: failed.length ? evidenceFailureText(id, failed) : null });
  };

  if (solved) return <SolvedScreen article={solved} again={() => setSolved(null)} />;
  if (done) {
    return (
      <PortalPage icon={MessageSquareText} title="Report an issue" subtitle="Your issue is with the support team.">
        <div className="mx-auto flex w-full max-w-2xl flex-col items-center gap-4 rounded-xl border border-[#E2E5EC] bg-white px-6 py-10 text-center">
          <div className="grid h-14 w-14 place-items-center rounded-full bg-emerald-50 text-emerald-600"><CheckCircle2 size={30} /></div>
          <h2 className="m-0 text-xl font-semibold">Thanks, we&apos;ve got it</h2>
          <p className="m-0 text-[13.5px] text-[#64748B]">Your issue number is <b className="font-mono text-[#005B96]">#{done.id}</b>. Keep it if you call the desk.</p>
          <div className="w-full max-w-lg text-left"><PriorityLine impact={affected} urgency={urgency} process="incident" /></div>
          {done.attachNote && <p className="m-0 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800">{done.attachNote}</p>}
          <div className="w-full max-w-lg rounded-xl border border-[#EEF1F5] bg-[#FAFBFD] p-4 text-left text-[12.5px] text-[#475569]">
            <div className="mb-2 text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]">What happens next</div>
            <NextSteps items={[
              "The team that looks after this picks it up and replies here and by email.",
              "If they need something from you, the status says Awaiting your reply.",
              "When it's fixed you can rate how we did, or reopen it within 7 days if it isn't.",
            ]} />
          </div>
          <div className="flex flex-wrap justify-center gap-2">
            <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(done.id)}`}><Btn variant="primary">Track this issue</Btn></Link>
            <Btn onClick={() => { setDone(null); reset(); }}>Report another</Btn>
            <Link href="/helpdesk/portal"><Btn>Back to Self-service</Btn></Link>
          </div>
        </div>
      </PortalPage>
    );
  }

  const catName = catList.find((c) => String(c.id) === categoryId)?.name;
  return (
    <PortalPage icon={MessageSquareText} title="Report an issue" subtitle="Tell us what's wrong. We'll show a fix if we already have one."
      actions={<FillWithAiButton fill={fill} />}>
      <HowThisWorks>
        Use this when something you use for work is broken. Describe it in your own words: if a help article
        already explains the fix, it shows first, and “This solved it” ends here without a ticket. As you type,
        the questions you haven&apos;t answered are filled in for you (from the help article, then by AI when your
        organisation has it), each marked with where it came from and an Undo. “Who is affected” and “How urgent”
        set the priority with the same rules the support team uses, and you see the response and fix times before
        you send it. Your answers are kept in this tab if you leave and come back.
      </HowThisWorks>

      <div className="grid items-start gap-3 lg:grid-cols-[minmax(0,1fr)_320px] 2xl:grid-cols-[minmax(0,1fr)_380px]">
        <div className="flex min-w-0 flex-col gap-4 rounded-xl border border-[#E2E5EC] bg-white p-4">
          {draft.restored && <DraftBanner onDiscard={reset} />}
          <FillSummary fill={fill} />
          <RequiredLegend />
          {err && <FormError msg={err} />}

          <Question n={1} label="What's wrong?" required tag={<FillTagChip fill={fill} field="subject" />}
            error={tried ? subjectError : null} hint="A short title, e.g. “Can't print to the branch printer”.">
            <Input id="q-subject" value={subject} maxLength={140} onChange={(e) => setSubject(e.target.value)}
              placeholder="Short summary" aria-invalid={tried && !!subjectError} autoFocus />
          </Question>
          <div>
            <div className="mb-1 flex flex-wrap items-center gap-1.5 text-[12px] font-semibold text-[#475569]">Tell us more <span className="font-normal text-[#94A3B8]">(optional: what happened, when it started, what you tried)</span><FillTagChip fill={fill} field="description" /></div>
            <RichEditor value={description} onChange={setDescription} placeholder="Describe the issue… You can paste a screenshot here too." compact minHeight={120} ariaLabel="Describe the issue" />
          </div>

          <KnownIssueMatch text={`${subject} ${textOf(description)}`} />
          <KbFirst matches={matches} onSolved={(a) => { draft.clear(); setSolved(a); }} />
          <SimilarResolved text={`${subject} ${textOf(description)}`} />

          <Question n={2} label="Who is affected?" required tag={<FillTagChip fill={fill} field="impact" />}
            error={tried && !affected ? "Pick one: it sets the priority." : null}>
            <ChoiceCards id="q-affected" label="Who is affected?" options={AFFECTED} value={affected} onChange={(v) => setAffected(asLevel(v, "low"))} />
          </Question>
          <Question n={3} label="How urgent is it?" tag={<FillTagChip fill={fill} field="urgency" />}>
            <ChoiceCards label="How urgent is it?" options={URGENCY} value={urgency} onChange={(v) => setUrgency(asLevel(v, "medium"))} />
          </Question>
          <PriorityLine impact={affected} urgency={urgency} process="incident" />

          <div className="flex flex-col gap-4 border-t border-[#EEF1F5] pt-4">
            <div className="flex items-center gap-2"><span className="grid h-5 w-5 place-items-center rounded-full bg-[#005B96] text-[11px] font-bold text-white">4</span>
              <span className="text-[13px] font-semibold">More details</span><span className="text-[12px] text-[#94A3B8]">optional, but they help us fix it sooner</span></div>
            <div className="grid gap-4 md:grid-cols-2">
              <Question label="What's it about?" tag={<FillTagChip fill={fill} field="category" />}>
                <Select aria-label="What's it about?" value={categoryId} onChange={(e) => setCategoryId(e.target.value)}>
                  <option value="">Not sure</option>
                  {catList.filter((c) => c !== other).map((c) => <option key={c.id} value={String(c.id)}>{c.name}</option>)}
                </Select>
              </Question>
              {hasLocations && (  /* deploy 4: no locations set up = no question */
                <Question label="Where are you?" hint="Site, building and floor, so someone can find you.">
                  <LocationSelect value={locationId} onChange={setLocationId} ariaLabel="Where are you?" />
                </Question>
              )}
            </div>
            <Question label="Which device or system?" hint="Link it so the team has its details.">
              <AssetPicker value={asset} onChange={setAsset} />
            </Question>
            <Question label="Screenshots or files" hint="Paste a screenshot (Ctrl+V) or add files.">
              <EvidencePicker files={files} onChange={setFiles} disabled={busy} />
            </Question>
          </div>

          <div className="flex items-center justify-between gap-2 border-t border-[#EEF1F5] pt-4">
            <Link href="/helpdesk/portal"><Btn>Cancel</Btn></Link>
            <Btn variant="primary" className="!h-9 !px-4 !text-[13px]" busy={busy} onClick={submit}>Send to the support team</Btn>
          </div>
        </div>

        <aside className="flex flex-col gap-3 lg:sticky lg:top-4">
          <SideCard title="Your issue so far" icon={ListChecks}>
            <dl className="m-0 flex flex-col gap-2">
              <Row k="Issue" v={subject.trim() || "Not written yet"} muted={!subject.trim()} />
              <Row k="Affected" v={choiceLabel(AFFECTED, affected)} />
              <Row k="Urgency" v={choiceLabel(URGENCY, urgency)} />
              <Row k="About" v={catName || "Not sure"} muted={!catName} />
              {asset && <Row k="Device" v={asset.name} />}
              {files.length > 0 && <Row k="Files" v={`${files.length} attached`} />}
            </dl>
            <div className="mt-3 border-t border-[#EEF1F5] pt-3"><PriorityLine impact={affected} urgency={urgency} process="incident" boxed={false} /></div>
          </SideCard>
          <SideCard title="What happens next" icon={ClipboardCheck}>
            <NextSteps items={["You get an issue number straight away.", "The right team picks it up and replies.", "Follow it and reply in My requests."]} />
          </SideCard>
          <p className="m-0 flex items-start gap-1.5 px-1 text-[11.5px] text-[#94A3B8]"><Info size={13} className="mt-px shrink-0" /> Need something new instead of a fix? <Link href="/helpdesk/portal/request" className="font-semibold text-[#005B96] hover:underline">Request something</Link></p>
        </aside>
      </div>
    </PortalPage>
  );
}

function Row({ k, v, muted }: { k: string; v: string; muted?: boolean }) {
  return (
    <div className="flex gap-2">
      <dt className="w-16 shrink-0 text-[11.5px] font-semibold text-[#94A3B8]">{k}</dt>
      <dd className={`m-0 min-w-0 break-words ${muted ? "text-[#94A3B8]" : "text-[#0F172A]"}`}>{v}</dd>
    </div>
  );
}
