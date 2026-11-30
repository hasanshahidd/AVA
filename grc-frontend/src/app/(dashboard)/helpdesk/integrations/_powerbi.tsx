"use client";

// Service Desk Admin > Integrations > Power BI / OData: a read-only reporting key and the
// feed URL, with step-by-step "Get data > OData feed" instructions for Power BI and Excel.
// Private file: not a route. The feed itself is backend/grc/modules/itsm_integrations/odata.py.
import { useState } from "react";
import { BarChart3, Check, Copy } from "lucide-react";
import { Btn, Field, FormError, Input, Modal, Note, Section, Toggle, hdCall } from "../_admin";
import { ErrorBanner, Loading, useHd } from "../_ui";

type Feed = { tenant: string | null; entity_sets: string[]; page_max: number; fields: Record<string, string[]> };

function CopyLine({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex items-center gap-2 rounded-lg border border-[#E2E5EC] bg-[#F6F7FB] px-3 py-2">
      <code className="min-w-0 flex-1 break-all text-[12.5px]">{value}</code>
      <Btn variant="ghost" icon={copied ? <Check size={14} /> : <Copy size={14} />}
        onClick={() => { navigator.clipboard?.writeText(value); setCopied(true); }}>{copied ? "Copied" : "Copy"}</Btn>
    </div>
  );
}

function FeedKeyDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState("Power BI");
  const [freeText, setFreeText] = useState(false);
  const [raw, setRaw] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/itsm-integrations/api-keys", { name, scopes: freeText ? ["reporting:read", "reporting:free_text"] : ["reporting:read"] });
    setBusy(false);
    if (r.ok) { setRaw(r.data.key); onDone(); } else setErr(r.error || "Could not create the key.");
  };
  return (
    <Modal open onClose={onClose} title="New read-only reporting key" subtitle="For Power BI, Excel or any OData client. It can read the feed and nothing else."
      footer={raw ? <Btn variant="primary" onClick={onClose}>Done</Btn> : <>
        <Btn variant="ghost" onClick={onClose}>Cancel</Btn>
        <Btn variant="primary" busy={busy} disabled={!name.trim()} onClick={save}>Create key</Btn></>}>
      {raw ? (
        <div className="space-y-2">
          <Note>This is the key. Paste it as the <b>Password</b> when Power BI or Excel asks for Basic credentials. It is not shown again, so store it somewhere safe now.</Note>
          <CopyLine value={raw} />
        </div>
      ) : (
        <div className="space-y-4">
          <Field label="Name" required hint="Who uses it, e.g. “Finance Power BI” or “Service review workbook”.">
            <Input value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
          </Field>
          <div className="space-y-1">
            <Toggle checked={freeText} onChange={setFreeText} label="Include free text (worklog notes and CSAT comments)" />
            <p className="m-0 text-[12px] text-slate-500">Off by default: these fields hold what agents and customers wrote, which can include personal details. Leave it off unless the report needs them.</p>
          </div>
          <FormError msg={err} />
        </div>
      )}
    </Modal>
  );
}

const Step = ({ n, children }: { n: number; children: React.ReactNode }) => (
  <li className="flex gap-2.5"><span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-[#005B96] text-[11px] font-semibold text-white">{n}</span><span>{children}</span></li>
);

export function PowerBiFeed({ onKeyCreated }: { onKeyCreated: () => void }) {
  const feed = useHd<Feed>("/itsm-integrations/reporting-feed");
  const [open, setOpen] = useState(false);
  const f = feed.data;
  const origin = typeof window !== "undefined" ? window.location.origin : "";
  const url = f?.tenant ? `${origin}/api/itsm-integrations/odata/${f.tenant}` : "";

  return (
    <Section title="Power BI / OData" description="A read-only feed of tickets, time logged, SLA outcomes and CSAT for Power BI, Excel or any OData client."
      action={<Btn variant="primary" icon={<BarChart3 size={14} />} onClick={() => setOpen(true)}>Create read-only key</Btn>}>
      <div className="space-y-4 rounded-xl border border-[#EEF1F5] bg-white p-5 text-[12.5px] text-slate-700">
        <div className="rounded-lg border border-[#DCE7F3] bg-[#F3F8FC] px-4 py-3 leading-relaxed">
          <b className="text-[#0F172A]">How this works.</b> First create a read-only key with the button above. The key can only
          read this feed: it cannot create tickets, send alerts or change anything. Then paste the feed URL into Power BI or
          Excel and sign in with Basic credentials (any user name, the key as the password). Each refresh reads the live
          Help Desk data. Revoke the key in the API keys table above to cut access.
        </div>

        {feed.error ? <ErrorBanner msg={feed.error} /> : feed.loading ? <Loading what="feed details" /> : !url ? (
          <Note>The feed URL needs your tenant ID, which could not be read for this session. Sign in again through your organisation&apos;s address.</Note>
        ) : (<>
          <Field label="Feed URL"><CopyLine value={url} /></Field>

          <div className="grid gap-5 md:grid-cols-2">
            <div>
              <h3 className="m-0 mb-2 text-[13.5px] font-semibold text-[#0F172A]">Power BI Desktop</h3>
              <ol className="m-0 list-none space-y-2 p-0">
                <Step n={1}>Home → <b>Get data</b> → <b>OData feed</b>.</Step>
                <Step n={2}>Choose <b>Basic</b>, paste the feed URL above and click <b>OK</b>.</Step>
                <Step n={3}>When asked for credentials pick <b>Basic</b>: User name <code>powerbi</code> (any text), Password = your read-only key. Apply it to the feed URL level.</Step>
                <Step n={4}>Tick the tables you want ({(f?.entity_sets || []).join(", ")}) and click <b>Load</b>.</Step>
                <Step n={5}>For scheduled refresh in the Power BI service, open the semantic model&apos;s settings → <b>Data source credentials</b> → Basic, with the same key. If this server is not reachable from the internet, add it to an on-premises data gateway.</Step>
              </ol>
            </div>
            <div>
              <h3 className="m-0 mb-2 text-[13.5px] font-semibold text-[#0F172A]">Excel</h3>
              <ol className="m-0 list-none space-y-2 p-0">
                <Step n={1}><b>Data</b> → <b>Get Data</b> → <b>From Other Sources</b> → <b>From OData Feed</b>.</Step>
                <Step n={2}>Paste the feed URL above and click <b>OK</b>.</Step>
                <Step n={3}>Pick <b>Basic</b>: User name <code>excel</code> (any text), Password = your read-only key, then <b>Connect</b>.</Step>
                <Step n={4}>Choose the tables, then <b>Load</b>. <b>Data</b> → <b>Refresh All</b> fetches the latest figures.</Step>
              </ol>
            </div>
          </div>

          <details className="rounded-lg border border-[#EEF1F5] px-4 py-3">
            <summary className="cursor-pointer font-medium text-[#0F172A]">Tables, fields and filters</summary>
            <div className="mt-2 space-y-2">
              {Object.entries(f?.fields || {}).map(([set, fields]) => (
                <p key={set} className="m-0"><b>{set}:</b> {fields.join(", ")}</p>
              ))}
              <p className="m-0">Each page returns up to {f?.page_max} rows; Power BI and Excel fetch the next pages automatically. A key may make 120 requests a minute.</p>
              <p className="m-0">Scripts can send the key in an <code>X-API-Key</code> header instead, and narrow a table with <code>$select</code>, <code>$filter</code> (eq, ne, gt, ge, lt, le joined by <code>and</code>), <code>$orderby</code>, <code>$top</code>, <code>$skip</code> and <code>$count=true</code>, e.g.</p>
              <CopyLine value={`${url}/Tickets?$filter=CreatedAt ge 2026-01-01T00:00:00Z and StatusCategory eq 'Open'`} />
            </div>
          </details>
        </>)}
      </div>
      {open && <FeedKeyDialog onClose={() => setOpen(false)} onDone={onKeyCreated} />}
    </Section>
  );
}
