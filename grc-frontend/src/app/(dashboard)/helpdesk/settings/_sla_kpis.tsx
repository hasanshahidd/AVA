"use client";

/**
 * Settings → SLA policies: the KPI strip. Each number opens exactly what it counts:
 * policies → the table below, priorities covered → Priority targets, holidays this year →
 * exactly those dates (Holiday lists ?year=), tickets at risk → the ticket list filtered the same way (sla=at_risk, as on the
 * dashboard), with Back returning here.
 */
import { KpiStrip, KpiTile } from "../_kit";
import { useHd } from "../_ui";
import { drillHref } from "../_drill";
import { holidaysInYear } from "./_sla_calendar";

export function SlaKpis() {
  const slas = useHd<{ slas: any[] }>("/helpdesk/sla");
  const pri = useHd<{ priorities: any[] }>("/helpdesk/priorities");
  const hol = useHd<{ holiday_lists: any[] }>("/helpdesk/holiday-lists");
  const tix = useHd<{ tickets: any[] }>("/helpdesk/tickets");

  const policies = slas.data?.slas || [];
  const enabled = policies.filter((s) => s.enabled);
  const active = (pri.data?.priorities || []).filter((p) => !p.disabled);
  const covered = new Set(enabled.flatMap((s) => (s.priorities || []).map((p: any) => p.priority_id)));
  const coveredN = active.filter((p) => covered.has(p.id)).length;
  const year = new Date().getFullYear();
  const holidays = holidaysInYear(hol.data?.holiday_lists || [], year).length;
  const atRisk = (tix.data?.tickets || []).filter((t) => t.sla_state === "at_risk").length;
  const dash = (loading: boolean, error: string | null, v: number) => (loading ? "…" : error ? "?" : v);

  return (
    <KpiStrip>
      <KpiTile label="Policies" value={dash(slas.loading, slas.error, enabled.length)}
        sub={policies.length === enabled.length ? "all enabled" : `${policies.length - enabled.length} disabled`}
        hint="SLA policies that are switched on. Opens the policy table below."
        onClick={() => document.getElementById("sla-policies")?.scrollIntoView({ behavior: "smooth", block: "start" })} />
      <KpiTile label="Priorities covered" value={pri.loading || slas.loading ? "…" : `${coveredN} of ${active.length}`}
        tone={!pri.loading && coveredN < active.length ? "warn" : "default"}
        sub={coveredN < active.length ? "some priorities have no target" : "every priority has a target"}
        hint="Active priorities with a response and resolution time in an enabled policy. Opens Priority targets."
        href="/helpdesk/settings/service-levels?tab=sla-targets" />
      <KpiTile label={`Holidays in ${year}`} value={dash(hol.loading, hol.error, holidays)}
        tone={!hol.loading && !hol.error && !holidays ? "warn" : "default"}
        sub={holidays ? "public holidays, not weekly offs" : `none dated ${year} yet`} hint={`Public holidays dated ${year} in all holiday lists. Opens exactly those dates.`}
        href={`/helpdesk/settings/holidays?year=${year}`} />
      <KpiTile label="Tickets at risk" value={dash(tix.loading, tix.error, atRisk)} tone={atRisk ? "warn" : "good"}
        sub="open, deadline close" hint="Open tickets whose next SLA deadline is close. Opens exactly these tickets."
        href={drillHref({ sla: "at_risk" }, "/helpdesk/settings/service-levels?tab=sla")} />
    </KpiStrip>
  );
}
