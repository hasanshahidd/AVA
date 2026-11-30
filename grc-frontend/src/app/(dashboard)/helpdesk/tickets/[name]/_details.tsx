"use client";

/** The Details tab (rd-ticket): requester (customer, contact, location), record facts (source, created, CSAT,
 *  related finding), custom fields, tags, watchers, time spent and the external ITSM sync. Every editor is the
 *  one the page used before; only the layout is new. Private file: not a route. */
import Link from "next/link";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";
import { useHd } from "../../_ui";
import { TicketLocation } from "./_location";
import { TicketCustomFields } from "./_customfields";
import { ItsmSyncCard } from "./_itsmsync";
import { Card, RailRow } from "./_kit";

export function DetailsTab({ t, data, name, canEdit, act, reload, onNote, properties }: {
  t: any; data: any; name: string; canEdit: boolean; properties?: React.ReactNode; // a change's properties (not in its rail)
  act: (path: string, body: any, ok: string) => Promise<boolean>; reload: () => void; onNote: (msg: string) => void;
}) {
  const { data: custData } = useHd<any>("/helpdesk/customers");
  const customers: any[] = custData?.customers || [];
  const id = t.name || name;
  const stars = Math.round((t.feedback_rating || 0) * 5);
  return (
    <div className="grid gap-3 xl:grid-cols-2">
      {properties && <Card title="Properties" sub="Priority, department, team and owner of this change; its status follows the change steps.">{properties}</Card>}
      <Card title="Requester" sub="Who raised it and where they are.">
        <RailRow label="Customer">
          <ComboBoxInput ariaLabel="Customer" value={t.customer_id ? String(t.customer_id) : ""} allowCustom={false} displayLabelInsteadOfValue
            disabled={!canEdit || !customers.length} placeholder={customers.length ? "None" : "No customers"}
            options={customers.map((c) => ({ value: String(c.name), label: c.customer_name || c.name }))}
            onChange={(v) => act("update", { customer_id: v ? Number(v) : null }, "Customer updated.")} />
        </RailRow>
        <RailRow label="Contact">
          <input key={t.contact || ""} defaultValue={t.contact || ""} type="email" placeholder="person@company.com" aria-label="Contact" disabled={!canEdit}
            onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }}
            onBlur={(e) => {
              const v = e.target.value.trim();
              if (v === (t.contact || "")) return;
              if (v && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v)) { e.target.value = t.contact || ""; onNote("That contact isn't an email address, so it wasn't saved."); return; }
              act("update", { contact: v || null }, "Contact updated.");
            }}
            className="w-full rounded border border-slate-200 bg-white px-2.5 py-1.5 text-[12.5px] text-slate-800 outline-none placeholder:text-slate-400 focus:border-[var(--color-base)] disabled:bg-slate-50" />
        </RailRow>
        <div className="mt-2"><TicketLocation name={id} loc={data?.location} onChanged={reload} /></div>
      </Card>

      <Card title="Record" sub="Where it came from and how it went.">
        {/* owner #32: source and created live once, in the rail footer; only the finding link stays here */}
        {t.source_kind === "vulnerability" && t.source_finding_id && (
          <p className="m-0 mb-1 text-[12px] text-[#64748B]">Raised from <Link href={`/vulnerabilities/${encodeURIComponent(String(t.source_finding_id))}`}
            className="font-medium text-[var(--color-base)] hover:underline">{t.source || "a vulnerability finding"}</Link></p>
        )}
        {t.feedback_rating ? <RailRow label="Satisfaction"><span title={`${stars} out of 5`}>{"★".repeat(stars)}<span className="ml-1 text-xs text-slate-400">{stars}/5</span></span></RailRow> : null}
        {t.feedback_comment && (
          <div className="mt-1 rounded-lg bg-[#F9FAFC] px-3 py-2">
            <div className="text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Requester's feedback</div>
            <p className="m-0 mt-0.5 whitespace-pre-wrap break-words text-[12.5px] text-[#334155]">{t.feedback_comment}</p>
          </div>
        )}
        {(t.cve_id || t.finding_id) && (
          <RailRow label="Finding">
            <Link href={t.finding_id ? `/vulnerabilities/${encodeURIComponent(String(t.finding_id))}` : `/vulnerabilities?q=${encodeURIComponent(String(t.cve_id))}`}
              className="font-medium text-[var(--color-base)] hover:underline">
              {String(t.cve_id || `Finding #${t.finding_id}`)} →
            </Link>
          </RailRow>
        )}
        <div className="mt-2"><ItsmSyncCard name={id} /></div>
      </Card>

      <Card title="Fields" sub="Your workspace's own fields for this kind of ticket.">
        <TicketCustomFields name={id} block={data?.custom_fields} onChanged={reload} />

      </Card>


    </div>
  );
}
