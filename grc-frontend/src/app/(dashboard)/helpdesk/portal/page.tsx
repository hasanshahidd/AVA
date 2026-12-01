"use client";

/**
 * Requester portal home — "Self-service" (rd-portal).
 *
 * Greeting, one big search ("What do you need help with?") with live help-article and catalogue results,
 * the two ways in (Report an issue / Request something), the requester's own requests as clickable counts
 * (each opens My requests filtered to exactly those), what they asked for recently, the most requested
 * catalogue items and the most read help articles. The search is in the URL (?q=), so Back keeps it.
 */
import { Suspense, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  ArrowRight, BookOpen, ClipboardList, FileText, LifeBuoy, ListTodo, MessageSquareText, Search, ShieldCheck, TrendingUp,
} from "lucide-react";
import { apiClient } from "@/lib/api";
import { useQueryParam } from "@/lib/useQueryParam";
import { isHtml, htmlToText } from "@/components/editor/content";
import { Loading, timeAgo, useHd } from "../_ui";
import { Btn } from "../_admin";
import { EmptyCta, KpiStrip, KpiTile } from "../_kit";
import { HowThisWorks } from "../_how";
import { useKbMatches } from "./_kb_first";
import { BUCKET_LABEL, CategoryIcon, StatusChip, bucketOf } from "./_portal_ui";
import { PortalAnnouncements } from "./_announcements"; // r15: portal announcements
import { AssistantButton } from "./_assistant"; // r18: virtual agent chat
import { KnownIssuesPanel } from "./_known_issues"; // r18: published known errors
import { itemHref, normalise, searchItems } from "./request/_catalogue";

const plain = (v: string) => (isHtml(v) ? htmlToText(v) : v);

export default function PortalHomePage() {
  return <Suspense fallback={<Loading what="Self-service" />}><PortalHome /></Suspense>;
}

function useFirstName(): string {
  const [n, setN] = useState("");
  useEffect(() => {
    apiClient.get("/auth/me").then((r: any) => {
      const u = r?.data?.user || r?.data || {};
      const full = String(u.display_name || u.full_name || u.username || "").trim();
      setN(full.includes("@") ? "" : full.split(/\s+/)[0]);
    }).catch(() => { /* the greeting just has no name */ });
  }, []);
  return n;
}

const greeting = () => { const h = new Date().getHours(); return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening"; };

function PortalHome() {
  const name = useFirstName();
  const [q, setQ] = useQueryParam<string>("q", "", (v) => v.length <= 200);
  const mine = useHd<{ tickets: any[] }>("/helpdesk/portal/my-requests");
  const approvals = useHd<{ approvals: any[] }>("/helpdesk/portal/my-approvals");
  const cat = useHd<any>("/helpdesk/portal/catalogue");
  const tpl = useHd<any>("/helpdesk/portal/templates");
  const popular = useHd<{ items: { id: number; requests: number }[] }>("/helpdesk/portal/popular");
  const kb = useHd<{ articles: any[] }>("/helpdesk/portal/kb");

  const items = useMemo(() => normalise(cat.data, tpl.data), [cat.data, tpl.data]);
  const tickets = mine.data?.tickets || [];
  const count = (b: string) => tickets.filter((t) => bucketOf(t) === b).length;
  const toRate = tickets.filter((t) => t.to_rate).length; // the server's one "waiting for your rating" rule (same as My requests)
  const waiting = approvals.data?.approvals?.length ?? 0;
  const top = (popular.data?.items || []).map((p) => ({ p, i: items.find((x) => x.requestItemId === p.id) })).filter((x) => x.i);
  const read = [...(kb.data?.articles || [])].sort((a, b) => (b.views || 0) - (a.views || 0)).slice(0, 5);
  const recent = tickets.slice(0, 5);

  return (
    <div className="flex w-full flex-col gap-3 text-[#0F172A]">
      <PortalAnnouncements />
      <section className="rounded-xl border border-[#E2E5EC] bg-gradient-to-br from-[#005B96] to-[#014A81] px-5 py-4 text-white">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wider text-white/70"><LifeBuoy size={14} /> Self-service</div>
          <AssistantButton />
        </div>
        <h1 className="m-0 mt-1 text-[24px] font-semibold">{greeting()}{name ? `, ${name}` : ""}</h1>
        <p className="m-0 mt-0.5 text-[13.5px] text-white/80">Find an answer, report a problem or ask for something new.</p>
        <div className="relative mt-3">
          <Search size={18} className="absolute left-4 top-1/2 -translate-y-1/2 text-slate-400" />
          <input value={q} onChange={(e) => setQ(e.target.value || null, { replace: true })} aria-label="What do you need help with?"
            placeholder="What do you need help with? e.g. VPN, printer, new laptop, password"
            className="h-12 w-full rounded-xl border-0 bg-white pl-11 pr-3 text-[15px] text-[#0F172A] shadow-sm outline-none placeholder:text-[#94A3B8] focus:ring-4 focus:ring-white/30" />
        </div>
      </section>

      <HowThisWorks>
        This is your starting point for anything you need from the support teams. Type in the search box to see help
        articles that may answer it straight away and things you can request; nothing is sent until you choose. Use
        Report an issue when something is broken, and Request something when you need something new. The numbers under
        My requests are your own requests only: click one to see exactly those. Approvals waiting on you appear when
        someone needs your sign-off.
      </HowThisWorks>

      {q.trim() ? <SearchResults q={q} items={items} /> : (
        <>
          <KnownIssuesPanel />
          <div className="grid gap-3 md:grid-cols-2">
            <BigCard href="/helpdesk/portal/report" icon={MessageSquareText} title="Report an issue"
              text="Something isn't working: your PC, an application, the network, a printer. We'll show a fix if we have one." />
            <BigCard href="/helpdesk/portal/request" icon={ClipboardList} title="Request something"
              text={`Equipment, software, access and more${items.length ? `: ${items.length} things you can ask for` : ""}.`} />
          </div>

          <section className="rounded-xl border border-[#E2E5EC] bg-white">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EEF1F5] px-4 py-2.5">
              <div><h2 className="m-0 text-[13.5px] font-bold">My requests</h2><p className="m-0 text-[12px] text-[#64748B]">Only yours. Click a number to see those requests.</p></div>
              <Link href="/helpdesk/portal/my-requests" className="inline-flex items-center gap-1 text-[12.5px] font-semibold text-[#005B96] hover:underline">All my requests <ArrowRight size={13} /></Link>
            </div>
            <div className="p-3">
              {mine.loading ? <p className="m-0 text-[13px] text-slate-400">Loading your requests…</p> : (
                <KpiStrip>
                  <KpiTile label="Open" value={count("open") + count("approval") + count("awaiting")} sub="not resolved yet" hint="Every request that isn't resolved or closed yet" href="/helpdesk/portal/my-requests?status=open" />
                  <KpiTile label={BUCKET_LABEL.awaiting} value={count("awaiting")} sub={count("awaiting") ? "the team asked you something" : "nothing to answer"} tone={count("awaiting") ? "warn" : "default"}
                    hint="Requests where the team is waiting for you" href="/helpdesk/portal/my-requests?status=awaiting" />
                  <KpiTile label={BUCKET_LABEL.approval} value={count("approval")} sub="before work starts" hint="Requests waiting for an approver" href="/helpdesk/portal/my-requests?status=approval" />
                  <KpiTile label="To rate" value={toRate} sub={toRate ? "resolved, not rated yet" : "all rated"} tone="good" hint="Resolved requests you haven't rated yet (rate them to tell the team how they did)"
                    href="/helpdesk/portal/my-requests?status=torate" />
                </KpiStrip>
              )}
              {waiting > 0 && (
                <Link href="/helpdesk/portal/my-approvals" className="mt-3 flex items-center gap-2 rounded-[10px] border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-900 hover:border-amber-300">
                  <ShieldCheck size={15} /> <b>{waiting}</b> {waiting === 1 ? "approval is" : "approvals are"} waiting on you <ArrowRight size={13} className="ml-auto" />
                </Link>
              )}
            </div>
          </section>

          <div className="grid gap-3 lg:grid-cols-2">
            <Panel title="Recent requests" subtitle="Your last requests and their status" href="/helpdesk/portal/my-requests" more="All my requests">
              {mine.loading ? null : recent.length === 0 ? (
                <EmptyCta icon={ListTodo} title="You haven't raised anything yet" hint="When you report an issue or request something it shows here, with its status."
                  action={<Link href="/helpdesk/portal/report"><Btn variant="primary">Report an issue</Btn></Link>} />
              ) : (
                <ul className="m-0 flex list-none flex-col divide-y divide-[#EEF1F5] p-0">
                  {recent.map((t) => (
                    <li key={t.name}>
                      <Link href={`/helpdesk/portal/my-requests/${encodeURIComponent(t.name)}`} className="flex items-center gap-3 py-2 hover:bg-[#FAFBFD]">
                        <span className="w-12 shrink-0 font-mono text-[11px] text-[#94A3B8]">#{t.name}</span>
                        <span className="min-w-0 flex-1 truncate text-[13px] font-medium" title={t.subject}>{t.subject || "Untitled request"}</span>
                        <StatusChip status={t.status} />
                        <span className="w-14 shrink-0 text-right text-[11px] text-[#94A3B8]">{timeAgo(t.created)}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
            <Panel title="Most requested" subtitle="What colleagues ask for most in the last 90 days; click to start that request with the form pre-picked" href="/helpdesk/portal/request" more="Browse the catalogue">
              {top.length === 0 ? (
                items.length ? (
                  <div className="grid gap-2 sm:grid-cols-2">
                    {items.slice(0, 6).map((i) => <ItemLink key={i.key} href={itemHref(i)} name={i.name} category={i.category} />)}
                  </div>
                ) : <EmptyCta icon={ClipboardList} title="Nothing to request yet" hint="Request items appear here once the team publishes them." />
              ) : (
                <div className="grid gap-2 sm:grid-cols-2">
                  {top.map(({ p, i }) => <ItemLink key={i!.key} href={itemHref(i!)} name={i!.name} category={i!.category} sub={`${p.requests} in 90 days`} />)}
                </div>
              )}
            </Panel>
          </div>

          <Panel title="Popular help articles" subtitle="Quick fixes other people found useful" href="/helpdesk/portal/kb" more="All help articles">
            {read.length === 0 ? <EmptyCta icon={BookOpen} title="No help articles yet" hint="The support team's how-to guides appear here once they publish them." /> : (
              <ul className="m-0 grid list-none gap-2 p-0 md:grid-cols-2">
                {read.map((a) => (
                  <li key={a.name}>
                    <Link href={`/helpdesk/portal/kb/${encodeURIComponent(a.name)}`} className="flex items-start gap-2 rounded-lg px-2 py-1.5 hover:bg-[#FAFBFD]">
                      <FileText size={15} className="mt-0.5 shrink-0 text-[#005B96]" />
                      <span className="min-w-0"><span className="block text-[13px] font-medium hover:text-[#005B96]">{a.title}</span>
                        <span className="block text-[11.5px] text-[#94A3B8]">{a.category || "General"}{a.views ? ` · read ${a.views} ${a.views === 1 ? "time" : "times"}` : ""}</span></span>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </>
      )}
    </div>
  );
}

function SearchResults({ q, items }: { q: string; items: ReturnType<typeof normalise> }) {
  const kb = useKbMatches(q);
  const hits = searchItems(items, q, plain).slice(0, 8);
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Panel title="Help articles" subtitle="These might answer it straight away" href={`/helpdesk/portal/kb?q=${encodeURIComponent(q.trim())}`} more="Search all articles">
        {kb.length === 0 ? <p className="m-0 text-[13px] text-[#64748B]">No article matches yet. Try other words.</p> : (
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {kb.map((a) => (
              <li key={a.name}><Link href={`/helpdesk/portal/kb/${encodeURIComponent(a.name)}`} className="flex items-start gap-2 rounded-lg px-2 py-1.5 hover:bg-[#FAFBFD]">
                <FileText size={15} className="mt-0.5 shrink-0 text-[#005B96]" />
                <span><span className="block text-[13px] font-medium">{a.title}</span>{(a.summary || a.category) && <span className="block text-[11.5px] text-[#94A3B8]">{a.summary || a.category}</span>}</span>
              </Link></li>
            ))}
          </ul>
        )}
      </Panel>
      <Panel title="Things you can request" subtitle={`${hits.length} ${hits.length === 1 ? "match" : "matches"} in the catalogue`} href={`/helpdesk/portal/request?q=${encodeURIComponent(q.trim())}`} more="Search the catalogue">
        {hits.length === 0 ? <p className="m-0 text-[13px] text-[#64748B]">Nothing in the catalogue matches.</p> : (
          <div className="grid gap-2 sm:grid-cols-2">{hits.map((i) => <ItemLink key={i.key} href={itemHref(i)} name={i.name} category={i.category} />)}</div>
        )}
      </Panel>
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#E2E5EC] bg-white px-4 py-3 lg:col-span-2">
        <span className="text-[13px] text-[#475569]">Not what you&apos;re looking for?</span>
        <div className="flex gap-2">
          <Link href={`/helpdesk/portal/report?subject=${encodeURIComponent(q.trim())}`}><Btn variant="primary" icon={<MessageSquareText size={14} />}>Report “{q.trim().slice(0, 40)}” as an issue</Btn></Link>
          <Link href="/helpdesk/portal/request"><Btn icon={<ClipboardList size={14} />}>Browse the catalogue</Btn></Link>
        </div>
      </div>
    </div>
  );
}

function BigCard({ href, icon: Icon, title, text }: { href: string; icon: typeof ClipboardList; title: string; text: string }) {
  return (
    <Link href={href} className="group flex items-center gap-4 rounded-xl border border-[#E2E5EC] bg-white p-4 transition hover:border-[#005B96] hover:shadow-md">
      <span className="grid h-14 w-14 shrink-0 place-items-center rounded-2xl bg-[#005B96]/10 text-[#005B96] transition group-hover:bg-[#005B96] group-hover:text-white"><Icon size={26} strokeWidth={1.75} /></span>
      <span className="min-w-0 flex-1"><span className="block text-[16px] font-semibold">{title}</span><span className="mt-0.5 block text-[12.5px] text-[#64748B]">{text}</span></span>
      <ArrowRight size={18} className="shrink-0 text-slate-300 transition group-hover:translate-x-0.5 group-hover:text-[#005B96]" />
    </Link>
  );
}

function Panel({ title, subtitle, href, more, children }: { title: string; subtitle: string; href: string; more: string; children: React.ReactNode }) {
  return (
    <section className="rounded-xl border border-[#E2E5EC] bg-white">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EEF1F5] px-4 py-2.5">
        <div><h2 className="m-0 text-[13.5px] font-bold">{title}</h2><p className="m-0 text-[12px] text-[#64748B]">{subtitle}</p></div>
        <Link href={href} className="inline-flex items-center gap-1 text-[12.5px] font-semibold text-[#005B96] hover:underline">{more} <ArrowRight size={13} /></Link>
      </div>
      <div className="p-3">{children}</div>
    </section>
  );
}

function ItemLink({ href, name, category, sub }: { href: string; name: string; category: string; sub?: string }) {
  return (
    <Link href={href} className="flex items-center gap-3 rounded-xl border border-[#E2E5EC] px-3 py-2.5 transition hover:border-[#005B96] hover:shadow-sm">
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[#005B96]/10 text-[#005B96]"><CategoryIcon name={category} size={17} /></span>
      <span className="min-w-0 flex-1"><span className="block truncate text-[13px] font-semibold" title={name}>{name}</span>
        <span className="block truncate text-[11.5px] text-[#94A3B8]">{category}{sub ? ` · ${sub}` : ""}</span></span>
      <TrendingUp size={14} className={`shrink-0 ${sub ? "text-emerald-500" : "text-transparent"}`} aria-hidden="true" />
    </Link>
  );
}
