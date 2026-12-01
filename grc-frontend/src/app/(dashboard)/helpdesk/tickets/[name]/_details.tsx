"use client";

/** The Details tab (r14: everything that is not worked every minute lives here, once): the customer and location,
 *  record facts (source, created, watchers, time, CSAT, related finding, business service, ITSM sync), the affected
 *  asset's security, knowledge, tags, contract cover and the workspace's own fields. Private file: not a route. */
import Link from "next/link";
import TicketContractsCard from "@/components/contracts/TicketContractsCard";
import { fmtDateTime } from "../../_dates";
import { TicketLocation } from "./_location";
import { TicketCustomFields } from "./_customfields";
import { ItsmSyncCard } from "./_itsmsync";
import { Knowledge } from "./_knowledge";
import { TicketTags } from "./_tags";
import { RailFooter } from "./_workspace";
import { ImpactedCis } from "./_impacted";
import { ImpactBlock } from "../../_impact";
import { CiSecurity } from "./_rail";
import { CustomerPicker } from "./_requester";
import { Card, RailRow } from "./_kit";

export function DetailsTab({ t, data, name, canEdit, act, reload }: {
  t: any; data: any; name: string; canEdit: boolean;
  act: (path: string, body: any, ok: string) => Promise<boolean>; reload: () => void; onNote?: (msg: string) => void;
}) {
  const id = t.name || name;
  const stars = Math.round((t.feedback_rating || 0) * 5);
  const isChange = t.process === "change";
  return (
    <div className="grid gap-3 xl:grid-cols-2">
      <Card title="Customer and location">
        <RailRow label="Customer"><CustomerPicker t={t} canEdit={canEdit} act={act} /></RailRow>
        <div className="mt-2"><TicketLocation name={id} loc={data?.location} onChanged={reload} /></div>
      </Card>

      <Card title="Record">
        <RailFooter t={t} name={id} created={fmtDateTime(t.created || t.creation)} />
        {t.business_service?.name && <RailRow label="Service">{t.business_service.name}</RailRow>}
        {t.source_kind === "vulnerability" && t.source_finding_id && (
          <RailRow label="Raised from"><Link href={`/vulnerabilities/${encodeURIComponent(String(t.source_finding_id))}`}
            className="font-medium text-[var(--color-base)] hover:underline">{t.source || "a vulnerability finding"}</Link></RailRow>
        )}
        {(t.cve_id || t.finding_id) && (
          <RailRow label="Finding">
            <Link href={t.finding_id ? `/vulnerabilities/${encodeURIComponent(String(t.finding_id))}` : `/vulnerabilities?q=${encodeURIComponent(String(t.cve_id))}`}
              className="font-medium text-[var(--color-base)] hover:underline">{String(t.cve_id || `Finding #${t.finding_id}`)} →</Link>
          </RailRow>
        )}
        {t.feedback_rating ? <RailRow label="Satisfaction"><span title={`${stars} out of 5`}>{"★".repeat(stars)}<span className="ml-1 text-xs text-slate-400">{stars}/5</span></span></RailRow> : null}
        {t.feedback_comment && <p className="m-0 mt-1 whitespace-pre-wrap break-words rounded-lg bg-[#F9FAFC] px-3 py-2 text-[12.5px] text-[#334155]">{t.feedback_comment}</p>}
        <div className="mt-2"><ItsmSyncCard name={id} /></div>
      </Card>

      {(t.ci?.security || isChange) && (
        <Card title={isChange ? "Configuration items" : "Asset security"}>
          {t.ci?.security && <CiSecurity sec={t.ci.security} assetId={t.ci.ava_asset_id} />}
          {isChange && <div className={t.ci?.security ? "mt-3" : ""}><ImpactedCis name={id} impacted={data?.impacted_cis} onChanged={reload} /></div>}
        </Card>
      )}

      {!isChange && (t.process || "incident") === "incident" && t.ci && (
        <Card title="What else this affects" className="xl:col-span-2">
          <ImpactBlock path={`/helpdesk/tickets/${encodeURIComponent(id)}/impact`} title="Downstream impact" />
        </Card>
      )}

      {!isChange && <Card title="Knowledge"><Knowledge name={id} kbLinks={data?.kb_links} onChanged={reload} /></Card>}

      <Card title="Tags and contract">
        <TicketTags name={id} tags={data?.tags} onChanged={reload} />
        {!isChange && Number(id) > 0 && <div className="mt-3"><TicketContractsCard ticketId={Number(id)} /></div>}
      </Card>

      <Card title="Fields">
        <TicketCustomFields name={id} block={data?.custom_fields} onChanged={reload} />
      </Card>
    </div>
  );
}
