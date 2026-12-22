"use client";

/**
 * Requester portal — "Request something" (rd-portal redesign).
 *
 * Browse the catalogue (search, AI "describe what you need", most requested, categories with icons and
 * counts), then a guided form, one concern per step:
 *   1 Category  2 Service (skipped when there is one)  3 Request  4 Details (the item page: what you'll get,
 *   who approves it, how long it takes, its questions)  5 Who & when (priority + SLA)  6 Review.
 * Step and choices live in the URL (?step=&cat=&svc=&item=: browser Back = previous step, reload = same
 * step); answers live in state and in a per-item draft in this tab, so Back, a step jump or a reload keeps
 * them. Messages show only after Next / Submit was tried. Submits POST /helpdesk/portal/requests with
 * process="service_request"; the confirmation names the ticket, the approval chain and the SLA.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowLeft, ArrowRight, BadgeCheck, Check, CheckCircle2, ClipboardList, Clock, Coins, Inbox, Layers, Search,
  ShieldCheck, Sparkles, TrendingUp, Users,
} from "lucide-react";
import { RichEditor } from "@/components/editor/RichEditor";
import { RichView } from "@/components/editor/RichView";
import { htmlToText, isEmptyHtml, isHtml, textToHtml, toEditorHtml } from "@/components/editor/content";
import { useQueryParam } from "@/lib/useQueryParam";
import { Loading, useHd } from "../../_ui";
import { Btn, FormError, Input, Select, Textarea, hdCall } from "../../_admin";
import { EmptyCta } from "../../_kit";
import { HowThisWorks } from "../../_how";
import { EvidencePicker, evidenceFailureText, uploadTicketEvidence } from "../../_evidence";
import { LocationSelect, useLocations } from "../../_location";
import { useSessionDraft } from "../../_use_draft";
import { AssetPicker, type PickedAsset } from "../_asset_picker";
import { FillSummary, FillTagChip, FillWithAiButton, refineDetails, useAutoFill } from "../_ai_fill";
import { KbFirst, SolvedScreen, useKbMatches, type KbRef } from "../_kb_first";
import { FOR_WHOM, HOW_SOON, asLevel, choiceLabel, matrixInput, type Answer, type Level } from "../_priority";
import {
  CategoryIcon, ChoiceCards, DraftBanner, NextSteps, PortalPage, PriorityLine, Question, RequiredLegend, StepIndicator,
  showFirstInvalid,
} from "../_portal_ui";
import { readWizard, wizardSearch } from "./_wizard_url";
import { GENERAL, groupCategories, normalise, searchItems, type Group, type Item } from "./_catalogue";
import { FormFields, aiFillBinds, answerText, answersPayload, missingQuestions, shownQuestions, type FormAnswers } from "../../_request_form";

// Catalogue / template descriptions may be editor HTML (or older plain text): cards and search use the text.
const plain = (v: string) => (isHtml(v) ? htmlToText(v) : v);
const STEPS = ["Category", "Service", "Request", "Details", "Who & when", "Review"];
const [S_CAT, S_SVC, S_ITEM, S_DETAILS, S_WHEN, S_REVIEW] = [0, 1, 2, 3, 4, 5];
const OTHER_KEY = "__other";
const hours = (h: number) => (h < 1 ? `${Math.round(h * 60)} minutes` : h === 1 ? "1 hour" : h < 48 ? `${h} hours` : `${Math.round(h / 24)} days`);
type Draft = { answers: Record<string, string>; form: FormAnswers; notes: string; affected: string; urgency: string; asset: PickedAsset | null; locationId: string };

export default function RequestSomething() {
  const hasLocations = useLocations().locations.length > 0;
  const cat = useHd<any>("/helpdesk/portal/catalogue");
  const tpl = useHd<any>("/helpdesk/portal/templates");
  const popular = useHd<{ items: { id: number; requests: number }[] }>("/helpdesk/portal/popular");
  const items = useMemo(() => normalise(cat.data, tpl.data), [cat.data, tpl.data]);
  const meta = useMemo(() => {
    const m = new Map<string, string>();
    (Array.isArray(cat.data?.categories) ? cat.data.categories : []).forEach((c: any) => c?.id != null && m.set(`c${c.id}`, String(c.description || "")));
    (Array.isArray(cat.data?.services) ? cat.data.services : []).forEach((s: any) => s?.id != null && m.set(`s${s.id}`, String(s.description || "")));
    return m;
  }, [cat.data]);
  const categories = useMemo(() => groupCategories(items, (k) => meta.get(k) || ""), [items, meta]);
  const servicesFor = (categoryKey: string | null): Group[] => {
    if (!categoryKey) return [];
    const m = new Map<string, Group>();
    items.filter((i) => i.categoryKey === categoryKey).forEach((i) => {
      const e = m.get(i.serviceKey) || { key: i.serviceKey, name: i.service || "General", description: meta.get(i.serviceKey) || "", count: 0 };
      e.count++; m.set(i.serviceKey, e);
    });
    return Array.from(m.values()).sort((a, b) => a.name.localeCompare(b.name));
  };

  const [step, setStep] = useState(0);
  const [categoryKey, setCategoryKey] = useState<string | null>(null);
  const [categoryName, setCategoryName] = useState("");
  const [serviceKey, setServiceKey] = useState<string | null>(null);
  const [serviceName, setServiceName] = useState("");
  const [search, setSearch] = useState("");
  const [item, setItem] = useState<Item | null>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [form, setForm] = useState<FormAnswers>({}); // r18: the item's request form answers
  const [notes, setNotes] = useState("");
  const [affected, setAffected] = useState<Answer>(""); // required: the requester answers it
  const [urgency, setUrgency] = useState<Level>("medium");
  const [asset, setAsset] = useState<PickedAsset | null>(null);
  const [locationId, setLocationId] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [errAt, setErrAt] = useState(-1); // a message belongs to the step where Next / Submit was tried
  const [done, setDone] = useState<{ id: string; item: Item; approval: boolean; attachNote: string | null } | null>(null);
  const [solved, setSolved] = useState<KbRef | null>(null);
  const loading = cat.loading || tpl.loading;
  const services = useMemo(() => servicesFor(categoryKey), [items, categoryKey, meta]); // eslint-disable-line react-hooks/exhaustive-deps

  // one draft per item: answers, notes, who/when, asset and place (files can't be kept)
  const draft = useSessionDraft<Draft>(`portal-request:${item?.key || ""}`, !!item && !done,
    { answers, form, notes, affected, urgency, asset, locationId }, ["answers", "form", "notes"],
    (d) => {
      setAnswers(d.answers || {}); setForm(d.form || {}); setNotes(d.notes || ""); setAffected(asLevel(d.affected, ""));
      setUrgency(asLevel(d.urgency, "medium")); setAsset(d.asset ?? null); setLocationId(d.locationId || "");
    });

  const pickCategory = (c: Group) => {
    setErr(null);
    if (c.key !== categoryKey) { // the same category again keeps what was picked under it
      setCategoryKey(c.key); setCategoryName(c.name); setServiceKey(null); setServiceName(""); setSearch(""); setItem(null);
    }
    const svcs = servicesFor(c.key);
    if (svcs.length === 1) {
      setServiceKey(svcs[0].key); setServiceName(svcs[0].name === "General" ? "" : svcs[0].name);
      setStep(S_ITEM);
    } else setStep(S_SVC);
  };
  const pickService = (s: Group) => {
    if (s.key !== serviceKey) { setServiceKey(s.key); setServiceName(s.name === "General" ? "" : s.name); setSearch(""); setItem(null); }
    setErr(null); setStep(S_ITEM);
  };
  const pickItem = (i: Item, fresh = false) => {
    setErr(null);
    if (!fresh && i.key === item?.key) return; // Back and pick the same item: every answer stays
    setItem(i); setAnswers({}); setForm({}); setNotes(""); setAffected(""); setUrgency(asLevel(i.urgency, "medium"));
  };
  const openItem = (i: Item) => {
    setCategoryKey(i.categoryKey); setCategoryName(i.category);
    setServiceKey(i.serviceKey); setServiceName(i.service);
    pickItem(i); setStep(S_DETAILS);
  };

  // Nothing fits: a catch-all item ("Other") the requester describes; the agent reclassifies at triage.
  const makeOther = (cKey = categoryKey, cName = categoryName, sKey = serviceKey, sName = serviceName): Item => ({
    key: OTHER_KEY, requestItemId: null, name: `Something else${cName ? ` in ${cName}` : ""}`, description: "",
    categoryKey: cKey || `n:${cName}`, category: cName, serviceKey: sKey || GENERAL, service: sName,
    approvalRequired: false, approver: null, team: null, slaHours: null, cost: null, departmentId: null,
    impact: "low", urgency: "medium", requestCategory: cName, requestSubcategory: "Other", defaultDescription: "", fields: [],
    form: [],
  });

  const missing = (it: Item | null) => (it?.fields || []).filter((f) => f.required && f.type !== "checkbox" && !(answers[f.key] || "").trim());
  const validate = (s: number): string | null => {
    if (s === S_CAT && !categoryKey) return "Choose a category to carry on.";
    if (s === S_SVC && !serviceKey) return "Choose a service to carry on.";
    if (s === S_ITEM && !item) return "Choose what you'd like to request.";
    if (s === S_DETAILS && item) {
      const m = [...missing(item), ...missingQuestions(item.form, form)];
      if (m.length) return `Answer ${m.length === 1 ? `“${m[0].label}”` : `the ${m.length} questions marked *`} to carry on.`;
      if (item.key === OTHER_KEY && isEmptyHtml(notes)) return "Describe what you need in “Anything else we should know?”.";
    }
    if (s === S_WHEN && !affected) return "Choose who it's for: it sets the priority.";
    return null;
  };
  const next = () => {
    const v = validate(step);
    if (v) { setErr(v); setErrAt(step); showFirstInvalid(); return; }
    setErr(null); setErrAt(-1); setStep((s) => Math.min(s + 1, STEPS.length - 1));
  };
  // Going back to the step this history entry came from pops it (like browser Back), so the in-page Back
  // button and the browser Back button walk the same history.
  const stepBackTo = (target: number) => {
    setErr(null);
    if (window.history.state?.hdWizFrom === target) window.history.back();
    else setStep(target);
  };
  const back = () => stepBackTo(step === S_ITEM && services.length === 1 ? S_CAT : Math.max(step - 1, 0));
  const jump = (i: number) => { if (i < step) stepBackTo(i === S_SVC && services.length === 1 ? S_CAT : i); };

  // ── step + choices live in the URL: browser Back = previous step, reload = same step ──
  const restoreFromUrl = (fresh: boolean) => {
    const w = readWizard(window.location.search);
    let s = w.step;
    const c = w.cat ? categories.find((x) => x.key === w.cat) : undefined;
    const svc = c && w.svc ? servicesFor(c.key).find((x) => x.key === w.svc) : undefined;
    const sName = svc ? (svc.name === "General" ? "" : svc.name) : "";
    const it = c && svc && w.item
      ? (w.item === OTHER_KEY ? makeOther(c.key, c.name, svc.key, sName)
        : items.find((i) => i.key === w.item && i.categoryKey === c.key && i.serviceKey === svc.key))
      : undefined;
    if (!c) s = 0;
    else if (s >= S_ITEM && !svc) s = S_SVC;
    else if (s >= S_DETAILS && !it) s = S_ITEM;
    setCategoryKey(c?.key ?? null); setCategoryName(c?.name ?? "");
    setServiceKey(svc?.key ?? null); setServiceName(sName);
    if (fresh || (it?.key ?? null) !== (item?.key ?? null)) { if (it) pickItem(it, fresh); else setItem(null); }
    setErr(null); setStep(s);
    const fixed = wizardSearch(window.location.search, { step: s, cat: c?.key ?? null, svc: svc?.key ?? null, item: it?.key ?? null });
    if (fixed !== window.location.search) window.history.replaceState({ hdWizFrom: window.history.state?.hdWizFrom }, "", `${window.location.pathname}${fixed}`);
  };
  const restoreRef = useRef(restoreFromUrl);
  restoreRef.current = restoreFromUrl;
  const doneRef = useRef(done);
  doneRef.current = done;
  const [urlReady, setUrlReady] = useState(false);
  useEffect(() => {
    if (loading || urlReady) return;
    restoreRef.current(false);
    setUrlReady(true);
  }, [loading, urlReady]);
  useEffect(() => {
    const onPop = () => {
      const fresh = !!doneRef.current; // Back from "submitted" starts a fresh request (no double submit)
      if (fresh) reset();
      restoreRef.current(fresh);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // Write each change back: a new step is a new history entry; a new choice on the same step is not.
  useEffect(() => {
    if (!urlReady || done) return;
    const { pathname, search: qs } = window.location;
    const want = wizardSearch(qs, { step, cat: categoryKey, svc: serviceKey, item: item?.key ?? null });
    if (want === qs) return;
    const from = readWizard(qs).step;
    if (from !== step) {
      // a pick usually advances the step in the same render: record it in the entry being left too,
      // so Back lands on that step with the choice still selected
      const left = wizardSearch(qs, { step: from, cat: categoryKey, svc: serviceKey, item: item?.key ?? null });
      if (left !== qs) window.history.replaceState({ hdWizFrom: window.history.state?.hdWizFrom }, "", `${pathname}${left}`);
      window.history.pushState({ hdWizFrom: from }, "", `${pathname}${want}`);
    } else window.history.replaceState({ hdWizFrom: window.history.state?.hdWizFrom }, "", `${pathname}${want}`);
  }, [urlReady, done, step, categoryKey, serviceKey, item?.key]);

  // Bring the top of the wizard into view whenever the step changes (not on first paint).
  const topRef = useRef<HTMLDivElement | null>(null);
  const firstRun = useRef(true);
  useEffect(() => {
    if (firstRun.current) { firstRun.current = false; return; }
    topRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [step]);

  // AI on the details: fills "How soon" and "Who is it for" from the notes, never over the requester's answers,
  // and (deploy 4) rewrites the notes into a clear request for this item, asking for what is missing as "Username: ___"
  const notesText = isEmptyHtml(notes) ? "" : htmlToText(notes);
  // owner 22 Dec: the item's own request form is answered too (choices, yes/no, AI tools, text) from what was typed
  const qFill = aiFillBinds(item?.form || [], form, setForm);
  const fill = useAutoFill({
    form: "portal_request_details",
    text: { notes: notesText, request: item?.name || "", category: item?.category || "", service: item?.service || "", ...qFill.text },
    paused: draft.restored,
    fields: {
      urgency: { value: urgency, set: (v) => setUrgency(asLevel(v, "medium")) },
      impact: { value: affected, set: (v) => setAffected(asLevel(v, "")) },
      notes: { value: notes, set: (v) => setNotes(v), refine: (ai) => refineDetails(ai, notes, notesText) },
      ...qFill.fields,
    },
    extra: item?.requestItemId != null && item.form.length ? { request_item: item.requestItemId } : undefined,
  });

  const answerLines = (): string[] => (item?.fields || []).map((f) => {
    const v = f.type === "checkbox" ? (answers[f.key] === "yes" ? "Yes" : "No") : (answers[f.key] || "").trim();
    return v ? `${f.label}: ${v}` : "";
  }).filter(Boolean);

  const submit = async () => {
    if (!item) return;
    for (let s = 0; s < S_REVIEW; s++) {
      const v = validate(s);
      if (v) { setErr(v); setErrAt(s); setStep(s); showFirstInvalid(); return; }
    }
    setBusy(true); setErr(null);
    const lines = answerLines(); // the details box is editor HTML; field answers follow as escaped lines
    const description = (isEmptyHtml(notes) ? toEditorHtml(item.defaultDescription) : notes) + (lines.length ? textToHtml(lines.join("\n")) : "");
    const body: Record<string, unknown> = {
      subject: item.name, description: description || null, process: "service_request",
      ...matrixInput(affected, urgency),
      request_category: item.requestCategory || item.category,
      request_subcategory: item.requestSubcategory || item.service || undefined,
      fields: answers,
    };
    if (item.form.length) body.answers = answersPayload(item.form, form);
    if (item.departmentId != null) body.department_id = item.departmentId;
    if (item.requestItemId != null) body.request_item_id = item.requestItemId;
    if (asset) body.ci_id = asset.id;
    if (locationId) body.location_id = Number(locationId);
    const r = await hdCall("post", "/helpdesk/portal/requests", body);
    if (!r.ok || !r.data?.name) {
      setBusy(false);
      // r18: a form answer the server refused says which one (the request item's form is checked there too)
      setErr(item.form.length && r.error?.startsWith("Required") ? `Some answers are missing: ${r.error.slice(10)}.`
        : "We couldn't send that just now. Your answers are kept: please try again.");
      setErrAt(step); return;
    }
    const id = String(r.data.name);
    const failed = files.length ? await uploadTicketEvidence(id, files) : [];
    setBusy(false);
    draft.clear();
    setDone({ id, item, approval: item.approvalRequired || r.data?.approval_state === "pending_approval", attachNote: failed.length ? evidenceFailureText(id, failed) : null });
    window.history.replaceState(null, "", window.location.pathname); // a reload starts a fresh request
  };

  const reset = () => {
    setDone(null); setStep(0); setCategoryKey(null); setCategoryName(""); setServiceKey(null); setServiceName("");
    setSearch(""); setItem(null); setAnswers({}); setForm({}); setNotes(""); setAffected(""); setUrgency("medium"); setAsset(null);
    setLocationId(""); setErr(null); setFiles([]);
  };

  if (solved) return <SolvedScreen article={solved} again={() => setSolved(null)} />;
  if (done) return <Done done={done} affected={affected} urgency={urgency} again={reset} />;

  const visible = items.filter((i) => i.categoryKey === categoryKey && i.serviceKey === serviceKey
    && (!search.trim() || [i.name, plain(i.description)].some((v) => v.toLowerCase().includes(search.trim().toLowerCase()))));
  const onDetails = step === S_DETAILS || step === S_WHEN;

  return (
    <div ref={topRef} className="scroll-mt-4">
      <PortalPage icon={ClipboardList} title="Request something" subtitle="Equipment, software, access and more: pick it, answer a few questions, done."
        actions={onDetails ? <FillWithAiButton fill={fill} /> : <Link href="/helpdesk/portal/report"><Btn>Something broken? Report an issue</Btn></Link>}>
        <HowThisWorks>
          Find what you need by searching, by describing it in your own words, or by browsing the categories. Each
          item shows what you&apos;ll get, who approves it and how long it usually takes. The form then asks one thing per
          step; Back and the step numbers keep every answer, and your answers are kept in this tab if you leave and
          come back. On the details steps, the questions you haven&apos;t answered are filled in for you from what you
          write (marked “AI”, with Undo). Before you send it you see the priority and the response and fulfilment
          times it will get, and after you send it you get a request number to track it in My requests.
        </HowThisWorks>

        {step > S_CAT && <StepIndicator steps={STEPS} step={step} onJump={jump} />}

        <div className="rounded-xl border border-[#E2E5EC] bg-white p-4">
          <FormError msg={errAt === step ? err : null} />
          {item && (step === S_WHEN || (step === S_DETAILS && (item.key === OTHER_KEY || item.fields.some((f) => f.required) || item.form.some((q) => q.required)))) && <RequiredLegend />}
          {loading ? <Loading what="the catalogue" /> : items.length === 0 ? (
            <EmptyCta icon={Inbox} title="Nothing to request yet" hint="No request items are published for you yet. If something is broken, report it and the team will help."
              action={<Link href="/helpdesk/portal/report"><Btn variant="primary">Report an issue</Btn></Link>} />
          ) : (
            <>
              {step === S_CAT && <Browse items={items} categories={categories} popular={popular.data?.items || []}
                categoryKey={categoryKey} onCategory={pickCategory} onItem={openItem} />}

              {step === S_SVC && (
                <div className="flex flex-col gap-4">
                  <StepHead title={`Which service in “${categoryName}”?`} hint="Pick the service your request is about; you choose the exact item next." />
                  <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                    {services.map((s) => <SelectCard key={s.key} icon={<Layers size={20} />} title={s.name} description={plain(s.description)}
                      meta={`${s.count} ${s.count === 1 ? "item" : "items"}`} selected={serviceKey === s.key} onClick={() => pickService(s)} />)}
                  </div>
                </div>
              )}

              {step === S_ITEM && (
                <div className="flex flex-col gap-4">
                  <StepHead title={`What would you like in “${serviceName || categoryName}”?`} hint="Pick the one that fits best; you add the details next." />
                  <div className="relative max-w-md">
                    <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                    <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder={`Search ${serviceName || categoryName}…`} aria-label="Search request items"
                      className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15" />
                  </div>
                  <div className="text-xs text-[#94A3B8]">{visible.length ? `${visible.length} ${visible.length === 1 ? "option" : "options"}` : "Nothing matches: pick “Something else” and describe it."}</div>
                  <div role="radiogroup" aria-label="Request items" className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                    {visible.map((i) => <ItemCard key={i.key} item={i} selected={item?.key === i.key} onClick={() => pickItem(i)} />)}
                    <button type="button" onClick={() => pickItem(makeOther())}
                      className={`flex flex-col rounded-xl border border-dashed p-4 text-left transition hover:shadow-sm ${item?.key === OTHER_KEY ? "border-[#005B96] bg-[#005B96]/5" : "border-slate-300 bg-white hover:border-[#005B96]/50"}`}>
                      <span className="block font-semibold text-[#0F172A]">Something else</span>
                      <span className="mt-1 block text-xs text-slate-500">Can&apos;t find it{categoryName ? ` in ${categoryName}` : ""}? Pick this and describe it.</span>
                    </button>
                  </div>
                </div>
              )}

              {step === S_DETAILS && item && (
                <div className="flex flex-col gap-5">
                  {draft.restored && <DraftBanner onDiscard={() => { draft.clear(); setAnswers({}); setForm({}); setNotes(""); setAffected(""); setUrgency(asLevel(item.urgency, "medium")); setAsset(null); setLocationId(""); }} />}
                  <ItemPage item={item} onSolved={(a) => { draft.clear(); setSolved(a); }} />
                  <FillSummary fill={fill} />
                  {item.fields.length > 0 && (
                    <div className="grid gap-4 md:grid-cols-2">
                      {item.fields.map((f) => (
                        <ItemQuestion key={f.key} f={f} value={answers[f.key] || ""} error={errAt === S_DETAILS && f.required && missing(item).includes(f)}
                          onChange={(v) => setAnswers((a) => ({ ...a, [f.key]: v }))} />
                      ))}
                    </div>
                  )}
                  {item.form.length > 0 && (
                    <FormFields questions={item.form} answers={form} onChange={setForm} showErrors={errAt === S_DETAILS} ci="portal"
                      tagFor={(q) => <FillTagChip fill={fill} field={`q${q.id}`} />} />
                  )}
                  <Question label="Anything else we should know?" required={item.key === OTHER_KEY} tag={<FillTagChip fill={fill} field="notes" />}
                    error={errAt === S_DETAILS && item.key === OTHER_KEY && isEmptyHtml(notes) ? "Describe what you need." : null}
                    hint="Why you need it, who it's for, when you need it by.">
                    <RichEditor value={notes} onChange={setNotes} compact minHeight={110} ariaLabel="Anything else we should know?"
                      placeholder={plain(item.defaultDescription) || "Add any details…"} />
                  </Question>
                </div>
              )}

              {step === S_WHEN && item && (
                <div className="flex flex-col gap-5">
                  <StepHead title="Who is it for, and how soon?" hint="These two answers set the priority, with the same rules the support team uses." />
                  <FillSummary fill={fill} />
                  <Question n={1} label="Who is it for?" required tag={<FillTagChip fill={fill} field="impact" />}
                    error={errAt === S_WHEN && !affected ? "Pick one: it sets the priority." : null}>
                    <ChoiceCards label="Who is it for?" options={FOR_WHOM} value={affected} onChange={(v) => setAffected(asLevel(v, "low"))} />
                  </Question>
                  <Question n={2} label="How soon do you need it?" tag={<FillTagChip fill={fill} field="urgency" />}>
                    <ChoiceCards label="How soon do you need it?" options={HOW_SOON} value={urgency} onChange={(v) => setUrgency(asLevel(v, "medium"))} />
                  </Question>
                  <PriorityLine impact={affected} urgency={urgency} process="service_request" />
                  <div className="grid gap-4 border-t border-[#EEF1F5] pt-4 md:grid-cols-2">
                    <Question label="Is it about a device or system?" hint="Optional: link it so the team has its details.">
                      <AssetPicker value={asset} onChange={setAsset} />
                    </Question>
                    {hasLocations && (  /* deploy 4: no locations set up = no question */
                      <Question label="Where are you?" hint="Optional: site, building and floor.">
                        <LocationSelect value={locationId} onChange={setLocationId} ariaLabel="Where are you?" />
                      </Question>
                    )}
                  </div>
                  <Question label="Attachments" hint="Optional: a quote, a form or a screenshot (paste with Ctrl+V).">
                    <EvidencePicker files={files} onChange={setFiles} disabled={busy} />
                  </Question>
                </div>
              )}

              {step === S_REVIEW && item && (
                <div className="flex flex-col gap-4">
                  <StepHead title="Check and send" hint="Everything you told us. Change anything before you send it." />
                  <dl className="m-0 divide-y divide-[#EEF1F5] overflow-hidden rounded-xl border border-[#EEF1F5] text-sm">
                    <ReviewRow label="Request" value={item.name} sub={[item.category, item.service].filter(Boolean).join(" › ")} onEdit={() => jump(S_ITEM)} />
                    {item.fields.map((f) => <ReviewRow key={f.key} label={f.label}
                      value={f.type === "checkbox" ? (answers[f.key] === "yes" ? "Yes" : "No") : answers[f.key] || "Not answered"} onEdit={() => jump(S_DETAILS)} />)}
                    {shownQuestions(item.form, form).map((q) => <ReviewRow key={`q${q.id}`} label={q.label}
                      value={answerText(form[String(q.id)]) || "Not answered"} onEdit={() => jump(S_DETAILS)} />)}
                    <ReviewRow label="Details" value={notesText || "None added"} onEdit={() => jump(S_DETAILS)} />
                    <ReviewRow label="For" value={choiceLabel(FOR_WHOM, affected)} onEdit={() => jump(S_WHEN)} />
                    <ReviewRow label="Needed" value={choiceLabel(HOW_SOON, urgency)} onEdit={() => jump(S_WHEN)} />
                    {asset && <ReviewRow label="Device" value={asset.name} onEdit={() => jump(S_WHEN)} />}
                    <ReviewRow label="Attachments" value={files.length ? files.map((f) => f.name).join(", ") : "None"} onEdit={() => jump(S_WHEN)} />
                  </dl>
                  <PriorityLine impact={affected} urgency={urgency} process="service_request" />
                  {item.approvalRequired && (
                    <div className="flex items-start gap-2 rounded-[10px] border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-900">
                      <ShieldCheck size={14} className="mt-0.5 shrink-0" />
                      <span>This needs approval first{item.approver ? ` from ${item.approver}` : ""}. The clock starts once it&apos;s approved.</span>
                    </div>
                  )}
                </div>
              )}

              {step > S_CAT && (
                <div className="mt-6 flex items-center justify-between gap-2 border-t border-[#EEF1F5] pt-4">
                  <Btn className="!h-9 !px-4 !text-[13px]" onClick={back} icon={<ArrowLeft size={14} />}>Back</Btn>
                  <div className="flex items-center gap-3">
                    <span className="hidden text-xs text-[#94A3B8] sm:inline">Step {step + 1} of {STEPS.length}</span>
                    {step < S_REVIEW
                      ? <Btn variant="primary" className="!h-9 !px-4 !text-[13px]" onClick={next}>Next <ArrowRight size={14} /></Btn>
                      : <Btn variant="primary" className="!h-9 !px-4 !text-[13px]" onClick={submit} busy={busy} icon={<Check size={14} />}>Send request</Btn>}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </PortalPage>
    </div>
  );
}

// ── browse (step 1) ─────────────────────────────────────────────────────────
function Browse({ items, categories, popular, categoryKey, onCategory, onItem }: {
  items: Item[]; categories: Group[]; popular: { id: number; requests: number }[];
  categoryKey: string | null; onCategory: (c: Group) => void; onItem: (i: Item) => void;
}) {
  const [q, setQ] = useQueryParam<string>("q", "", (v) => v.length <= 200);
  const hits = useMemo(() => searchItems(items, q, plain), [items, q]);
  const kb = useKbMatches(q);
  const top = popular.map((p) => ({ p, i: items.find((x) => x.requestItemId === p.id) })).filter((x) => x.i) as { p: { requests: number }; i: Item }[];
  return (
    <div className="flex flex-col gap-5">
      <div className="relative">
        <Search size={17} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-slate-400" />
        <input value={q} onChange={(e) => setQ(e.target.value || null, { replace: true })} aria-label="Search the catalogue" autoFocus
          placeholder="Search the catalogue, e.g. laptop, VPN access, new joiner"
          className="h-11 w-full rounded-xl border border-[#E2E5EC] bg-[#FAFBFD] pl-10 pr-3 text-[14px] outline-none focus:border-[#005B96] focus:bg-white focus:ring-2 focus:ring-[#005B96]/15" />
      </div>
      {q.trim() ? (
        <div className="flex flex-col gap-3">
          <div className="text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]">{hits.length} {hits.length === 1 ? "item" : "items"} match “{q.trim()}”</div>
          {hits.length ? (
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{hits.slice(0, 12).map((i) => <ItemCard key={i.key} item={i} showPath onClick={() => onItem(i)} />)}</div>
          ) : <p className="m-0 text-[13px] text-[#64748B]">Nothing in the catalogue matches. Try other words, describe it below, or browse the categories.</p>}
          {kb.length > 0 && (
            <div className="rounded-xl border border-[#E2E5EC] bg-[#FAFBFD] p-3 text-[12.5px]">
              <span className="font-semibold text-[#334155]">Help articles: </span>
              {kb.slice(0, 3).map((a, n) => <span key={a.name}>{n > 0 && " · "}<Link href={`/helpdesk/portal/kb/${encodeURIComponent(a.name)}`} className="text-[#005B96] hover:underline">{a.title}</Link></span>)}
            </div>
          )}
        </div>
      ) : (
        <>
          <AiFinder items={items} onItem={onItem} />
          {top.length > 0 && (
            <div>
              <div className="mb-2 flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]"><TrendingUp size={13} /> Most requested</div>
              <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
                {top.map(({ p, i }) => (
                  <button key={i.key} type="button" onClick={() => onItem(i)} title={`${p.requests} ${p.requests === 1 ? "request" : "requests"} in the last 90 days`}
                    className="flex items-center gap-3 rounded-xl border border-[#E2E5EC] bg-white px-3 py-2.5 text-left transition hover:border-[#005B96] hover:shadow-sm">
                    <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[#005B96]/10 text-[#005B96]"><CategoryIcon name={i.category} size={17} /></span>
                    <span className="min-w-0 flex-1"><span className="block truncate text-[13px] font-semibold" title={i.name}>{i.name}</span>
                      <span className="block text-[11.5px] text-[#94A3B8]">{i.category} · {p.requests} in 90 days</span></span>
                    <ArrowRight size={15} className="shrink-0 text-slate-300" />
                  </button>
                ))}
              </div>
            </div>
          )}
          <div>
            <div className="mb-2 text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]">Browse by category</div>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {categories.map((c) => <SelectCard key={c.key} icon={<CategoryIcon name={c.name} />} title={c.name} description={plain(c.description)}
                meta={`${c.count} ${c.count === 1 ? "item" : "items"}`} selected={categoryKey === c.key} onClick={() => onCategory(c)} />)}
            </div>
          </div>
        </>
      )}
    </div>
  );
}

/** "Describe what you need": the AI picks the catalogue item (auto-fill), the requester opens it or undoes it. */
function AiFinder({ items, onItem }: { items: Item[]; onItem: (i: Item) => void }) {
  const [need, setNeed] = useState("");
  const [pick, setPick] = useState("");
  const fill = useAutoFill({ form: "portal_request", text: { need }, fields: { item: { value: pick, set: (v) => setPick(v) } } });
  if (fill.ready && !fill.on) return null;
  const found = items.find((i) => i.key === pick);
  return (
    <div className="rounded-xl border border-[#005B96]/15 bg-[#F5F9FC] p-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <label htmlFor="hd-ai-need" className="text-[13px] font-semibold text-[#0F172A]">Not sure where to look? Describe what you need</label>
        <FillWithAiButton fill={fill} />
      </div>
      <Textarea id="hd-ai-need" value={need} maxLength={1000} rows={2} onChange={(e) => setNeed(e.target.value)}
        placeholder="e.g. I'm starting at the Gulberg branch next week and need a laptop and email" />
      {found ? (
        <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-white px-3 py-2 shadow-[0_0_0_1px_#E2E5EC]">
          <Sparkles size={14} className="text-[#005B96]" />
          <span className="text-[12.5px] text-[#475569]">Best match:</span>
          <span className="text-[13px] font-semibold">{found.name}</span>
          <FillTagChip fill={fill} field="item" />
          <Btn variant="primary" className="ml-auto" onClick={() => onItem(found)}>Open it <ArrowRight size={14} /></Btn>
        </div>
      ) : <div className="mt-2"><FillSummary fill={fill} /></div>}
    </div>
  );
}

// ── item page (step 4 header) ───────────────────────────────────────────────
function ItemPage({ item, onSolved }: { item: Item; onSolved: (a: KbRef) => void }) {
  const kb = useKbMatches(item.key === OTHER_KEY ? "" : item.name);
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_280px]">
      <div className="flex min-w-0 gap-3.5">
        <span className="grid h-12 w-12 shrink-0 place-items-center rounded-xl bg-[#005B96]/10 text-[#005B96]"><CategoryIcon name={item.category} size={22} /></span>
        <div className="min-w-0">
          <div className="text-[11.5px] text-[#94A3B8]">{[item.category, item.service].filter(Boolean).join(" › ")}</div>
          <h2 className="m-0 text-[17px] font-semibold">{item.name}</h2>
          <div className="mt-2 text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]">What you&apos;ll get</div>
          {item.description
            ? <RichView value={item.description} className="mt-0.5 text-[13px] text-[#334155]"><p className="m-0 mt-0.5 text-[13px] text-[#334155]">{item.description}</p></RichView>
            : <p className="m-0 mt-0.5 text-[13px] text-[#64748B]">{item.key === OTHER_KEY ? "Tell us what you need below and the team will route it." : "The team sets it up as described in your answers."}</p>}
        </div>
      </div>
      <dl className="m-0 flex flex-col gap-2.5 rounded-xl border border-[#EEF1F5] bg-[#FAFBFD] p-3.5 text-[12.5px]">
        <Fact icon={ShieldCheck} k="Approval" v={item.approvalRequired ? `Needed${item.approver ? `: ${item.approver}` : ""}` : "Not needed"} />
        <Fact icon={Clock} k="Usually done in" v={item.slaHours != null ? hours(item.slaHours) : "Set by its priority (shown before you send it)"} />
        {item.team && <Fact icon={Users} k="Done by" v={item.team} />}
        {item.cost != null && <Fact icon={Coins} k="Cost" v={item.cost.toLocaleString()} />}
      </dl>
      {kb.length > 0 && <div className="lg:col-span-2"><KbFirst matches={kb} onSolved={onSolved} /></div>}
    </div>
  );
}

function Fact({ icon: Icon, k, v }: { icon: typeof Clock; k: string; v: string }) {
  return (
    <div className="flex items-start gap-2">
      <Icon size={14} className="mt-0.5 shrink-0 text-[#005B96]" />
      <div className="min-w-0"><dt className="text-[11px] font-semibold text-[#94A3B8]">{k}</dt><dd className="m-0 text-[#0F172A]">{v}</dd></div>
    </div>
  );
}

function ItemQuestion({ f, value, error, onChange }: { f: Item["fields"][number]; value: string; error: boolean; onChange: (v: string) => void }) {
  const control = f.type === "textarea" ? <Textarea aria-label={f.label} value={value} onChange={(e) => onChange(e.target.value)} />
    : f.type === "select" ? (
      <Select aria-label={f.label} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Choose…</option>
        {f.options.map((o) => <option key={o} value={o}>{o}</option>)}
      </Select>
    ) : f.type === "checkbox" ? (
      <label className="inline-flex items-center gap-2 text-[13px]">
        <input type="checkbox" className="h-4 w-4 rounded border-slate-300 accent-[#005B96]" checked={value === "yes"} onChange={(e) => onChange(e.target.checked ? "yes" : "")} /> Yes
      </label>
    ) : <Input aria-label={f.label} type={f.type === "number" ? "number" : f.type === "date" ? "date" : "text"} value={value} onChange={(e) => onChange(e.target.value)} />;
  return <Question label={f.label} required={f.required} hint={f.hint} error={error ? "Please answer this." : null}>{control}</Question>;
}

// ── confirmation ────────────────────────────────────────────────────────────
function Done({ done, affected, urgency, again }: { done: { id: string; item: Item; approval: boolean; attachNote: string | null }; affected: Answer; urgency: Level; again: () => void }) {
  const { item } = done;
  return (
    <PortalPage icon={ClipboardList} title="Request something" subtitle="Your request is on its way.">
      <div className="mx-auto flex w-full max-w-2xl flex-col items-center gap-4 rounded-xl border border-[#E2E5EC] bg-white px-6 py-10 text-center">
        <div className="grid h-14 w-14 place-items-center rounded-full bg-emerald-50 text-emerald-600"><CheckCircle2 size={30} /></div>
        <h2 className="m-0 text-xl font-semibold">Request sent</h2>
        <p className="m-0 text-[13.5px] text-[#64748B]"><b className="text-[#0F172A]">{item.name}</b> · request number <b className="font-mono text-[#005B96]">#{done.id}</b></p>
        <div className="w-full max-w-lg text-left"><PriorityLine impact={affected} urgency={urgency} process="service_request" /></div>
        {done.attachNote && <p className="m-0 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800">{done.attachNote}</p>}
        <div className="w-full max-w-lg rounded-xl border border-[#EEF1F5] bg-[#FAFBFD] p-4 text-left text-[12.5px] text-[#475569]">
          <div className="mb-2 text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]">What happens next</div>
          <NextSteps items={[
            ...(done.approval ? [<span key="a"><BadgeCheck size={13} className="mr-1 inline text-amber-600" />It goes for approval{item.approver ? ` to ${item.approver}` : ""} first. The clock starts once it&apos;s approved, and you&apos;ll hear the decision.</span>] : []),
            `${item.team || "The team that looks after it"} picks it up${item.slaHours != null ? ` and usually finishes within ${hours(item.slaHours)}` : ""}.`,
            "You get updates here and by email, and can reply any time in My requests.",
          ]} />
        </div>
        <div className="flex flex-wrap justify-center gap-2">
          <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(done.id)}`}><Btn variant="primary">Track this request</Btn></Link>
          <Btn onClick={again}>Request something else</Btn>
          <Link href="/helpdesk/portal"><Btn>Back to Self-service</Btn></Link>
        </div>
      </div>
    </PortalPage>
  );
}

// ── small presentational helpers ────────────────────────────────────────────
function ItemCard({ item, selected, onClick, showPath }: { item: Item; selected?: boolean; onClick: () => void; showPath?: boolean }) {
  return (
    <button type="button" role={showPath ? undefined : "radio"} aria-checked={showPath ? undefined : !!selected} onClick={onClick}
      className={`relative flex flex-col rounded-xl border p-4 pr-10 text-left transition hover:shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#005B96]/40 ${
        selected ? "border-[#005B96] bg-[#005B96]/5 shadow-sm" : "border-slate-200 bg-white hover:border-[#005B96]/40"}`}>
      {!showPath && (
        <span aria-hidden="true" className={`absolute right-3 top-3 grid h-5 w-5 place-items-center rounded-full border ${selected ? "border-[#005B96] bg-[#005B96] text-white" : "border-slate-300 bg-white text-transparent"}`}>
          <Check size={12} strokeWidth={3} />
        </span>
      )}
      {showPath && <span className="mb-0.5 block text-[11px] text-[#94A3B8]">{[item.category, item.service].filter(Boolean).join(" › ")}</span>}
      <span className="block font-semibold text-[#0F172A]">{item.name}</span>
      {item.description && <span className="mt-1 line-clamp-2 block text-xs text-slate-500">{plain(item.description)}</span>}
      <span className="mt-2.5 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
        {item.approvalRequired && <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-amber-700"><ShieldCheck size={11} /> Needs approval</span>}
        {item.slaHours != null && <span className="inline-flex items-center gap-1"><Clock size={11} /> about {hours(item.slaHours)}</span>}
      </span>
    </button>
  );
}

function SelectCard({ icon, title, description, meta, selected, onClick }: {
  icon: React.ReactNode; title: string; description?: string; meta?: string; selected: boolean; onClick: () => void;
}) {
  return (
    <button type="button" onClick={onClick}
      className={`group flex items-center gap-3.5 rounded-xl border p-4 text-left transition hover:shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#005B96]/40 ${
        selected ? "border-[#005B96] bg-[#005B96]/5" : "border-slate-200 bg-white hover:border-[#005B96]/40"}`}>
      <span className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-[#005B96]/10 text-[#005B96] transition group-hover:bg-[#005B96] group-hover:text-white">{icon}</span>
      <span className="min-w-0 flex-1">
        <span className="block font-semibold text-[#0F172A]">{title}</span>
        {description && <span className="mt-0.5 line-clamp-2 block text-xs text-slate-500">{description}</span>}
        {meta && <span className="mt-1 block text-[11px] font-semibold text-[#005B96]">{meta}</span>}
      </span>
      <ArrowRight size={16} className="shrink-0 text-slate-300 transition group-hover:translate-x-0.5 group-hover:text-[#005B96]" />
    </button>
  );
}

function StepHead({ title, hint }: { title: string; hint?: string }) {
  return (
    <div>
      <h2 className="m-0 text-[16px] font-semibold text-[#0F172A]">{title}</h2>
      {hint && <p className="m-0 mt-0.5 text-[13px] text-[#64748B]">{hint}</p>}
    </div>
  );
}

function ReviewRow({ label, value, sub, onEdit }: { label: string; value: string; sub?: string; onEdit?: () => void }) {
  return (
    <div className="flex items-start gap-4 px-4 py-3">
      <dt className="w-32 shrink-0 text-[12px] font-semibold text-[#64748B]">{label}</dt>
      <dd className="m-0 min-w-0 flex-1 whitespace-pre-wrap break-words text-[#0F172A]">{value}{sub && <span className="block text-[11.5px] text-[#94A3B8]">{sub}</span>}</dd>
      {onEdit && <button type="button" onClick={onEdit} aria-label={`Change ${label.toLowerCase()}`}
        className="shrink-0 rounded-md px-1.5 text-[12px] font-semibold text-[#005B96] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#005B96]/40">Change</button>}
    </div>
  );
}

