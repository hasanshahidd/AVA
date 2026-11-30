"use client";

/**
 * Settings → General: "Routing setup" checklist (r5-ops). Tickets only route and escalate once
 * departments have default teams, support groups have L1 → L2 → L3 tiers, an agent status
 * exists and every team has members. Nothing is created here: each gap links to the screen that
 * fixes it. Data: GET /helpdesk/routing-setup.
 */
import Link from "next/link";
import { ArrowRight, CheckCircle2, AlertTriangle } from "lucide-react";
import { ErrorBanner, Loading, useHd } from "../_ui";
import { Section } from "../_admin";

type Item = { key: string; title: string; ok: boolean; detail: string; missing: string[]; more: number; link: string; cta: string };

export function RoutingSetupCard() {
  const { data, loading, error } = useHd<{ ready: boolean; items: Item[] }>("/helpdesk/routing-setup");
  const items = data?.items || [];
  return (
    <Section title="Routing setup"
      description={data?.ready ? "Everything tickets need to route, auto-assign and escalate is in place."
        : "Until these are done, some tickets arrive with no team or assignee, or can't escalate."}>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="routing setup" /> : (
        <ul className="m-0 flex list-none flex-col gap-2 p-0">
          {items.map((i) => (
            <li key={i.key} className={`rounded-xl border px-4 py-3 ${i.ok ? "border-[#E2E5EC] bg-white" : "border-amber-200 bg-amber-50/60"}`}>
              <div className="flex items-start gap-3">
                {i.ok ? <CheckCircle2 size={17} className="mt-0.5 shrink-0 text-emerald-600" />
                  : <AlertTriangle size={17} className="mt-0.5 shrink-0 text-amber-600" />}
                <div className="min-w-0 flex-1">
                  <div className="text-[13px] font-semibold text-[#0F172A]">{i.title}</div>
                  <div className="text-[12.5px] text-[#475569]">{i.detail}</div>
                  {!i.ok && i.missing.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1.5">
                      {i.missing.map((m) => <span key={m} className="rounded-full border border-amber-200 bg-white px-2 py-0.5 text-[11.5px] text-amber-800">{m}</span>)}
                      {i.more > 0 && <span className="px-1 py-0.5 text-[11.5px] text-amber-800">and {i.more} more</span>}
                    </div>
                  )}
                </div>
                {!i.ok && (
                  <Link href={i.link} className="inline-flex shrink-0 items-center gap-1 text-[12.5px] font-semibold text-[#005B96] hover:underline">
                    {i.cta} <ArrowRight size={13} />
                  </Link>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}
