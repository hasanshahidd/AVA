"use client";

/** Major incident on the ticket detail: the red banner on a declared major (comms
 *  owner, bridge link, linked children, broadcast update, resolve cascade), the
 *  "Part of major incident #N" line on a child, and the Declare button on an
 *  ordinary incident. Actions need tickets:edit + processes:manage (as the API). */
import { useState } from "react";
import Link from "next/link";
import { Siren, ExternalLink, X, Megaphone } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Btn, Input, Textarea, hdCall } from "../../_admin";
import { utcDate } from "../../_ui";
import { RichEditor } from "@/components/editor/RichEditor";
import { AiSuggest } from "../../_ai_assist";
import { fmtDateTime } from "../../_dates";

const plainText = (h: string) => h.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
const asHtml = (s: string) => `<p>${s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")}</p>`;

const httpUrl = (u?: string | null) => (u && /^https?:\/\//i.test(u) ? u : null);

/** `declaring`: the header's "Declare major incident" opened the declare form (rd-ticket: the button lives there). */
export function MajorIncident({ t, major, name, onChanged, declaring = false, onDeclaring }: {
  t: any; major: any; name: string; onChanged: () => void; declaring?: boolean; onDeclaring?: (open: boolean) => void;
}) {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:tickets:edit") && hasPermission("helpdesk:processes:manage");
  const base = `/helpdesk/tickets/${encodeURIComponent(name)}/major`;
  const [form, setForm] = useState(false);
  const [comms, setComms] = useState("");
  const [bridge, setBridge] = useState("");
  const [ids, setIds] = useState("");
  const [msg, setMsg] = useState("");
  const [fanOut, setFanOut] = useState(true);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [results, setResults] = useState<any[] | null>(null);

  const call = async (method: "post" | "delete", path: string, body: unknown, done: (d: any) => string) => {
    setBusy(true); setNote(null);
    const r = await hdCall(method, `${base}${path}`, body);
    setBusy(false);
    setNote(r.ok ? done(r.data) : r.error || "Something went wrong.");
    if (r.ok) onChanged();
    return r.ok;
  };

  // Child of a major: one line pointing at the parent.
  if (major?.parent) {
    return (
      <div className="flex items-center gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[12.5px] text-red-800">
        <Siren size={14} className="shrink-0" />
        Part of major incident
        <Link href={`/helpdesk/tickets/${encodeURIComponent(major.parent.name)}`} className="font-semibold hover:underline">
          #{major.parent.name} {major.parent.subject}
        </Link>
      </div>
    );
  }

  const declareForm = (
    <div className="mt-2 grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
      <Input aria-label="Comms owner email" placeholder="Comms owner email (optional)" value={comms} onChange={(e) => setComms(e.target.value)} />
      <Input aria-label="Bridge or war-room link" placeholder="Bridge / war-room link https://… (optional)" value={bridge} onChange={(e) => setBridge(e.target.value)} />
      <Btn variant="danger" busy={busy} onClick={async () => {
        if (await call("post", "/declare", { comms_owner: comms || null, bridge_url: bridge || null },
          () => (major?.is_major ? "Major incident details saved." : "Declared a major incident."))) { setForm(false); onDeclaring?.(false); }
      }}>{major?.is_major ? "Save" : "Declare"}</Btn>
    </div>
  );

  if (!major?.is_major) {
    // r10: a resolved, closed or cancelled ticket is finished: nothing to declare (the server refuses too)
    if (!canManage || (t.process || "incident") !== "incident" || t.status_category === "Resolved" || !declaring) return null;
    return (
      <div className="rounded-xl border border-red-200 bg-red-50/40 px-4 py-3">
        <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-red-700">
          <Siren size={14} /> Declare a major incident
          <button onClick={() => onDeclaring?.(false)} aria-label="Cancel" className="ml-auto text-slate-400 hover:text-slate-600"><X size={14} /></button>
        </div>
        <p className="m-0 mt-0.5 text-[12px] text-slate-500">Flags this incident to everyone, lets you link its child incidents and opens a root-cause analysis for it.</p>
        {declareForm}
        {note && <p className="mt-1.5 text-[12px] text-slate-500">{note}</p>}
      </div>
    );
  }

  const kids: any[] = major.children || [];
  const open = kids.filter((c) => !c.resolved);
  const bridgeUrl = httpUrl(major.bridge_url);
  const majorResolved = /resolved|closed/i.test(t.status_category || t.status || "");
  return (
    <div className="rounded-xl border-2 border-red-300 bg-red-50/70 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1.5 rounded-full bg-red-600 px-2.5 py-0.5 text-[11px] font-bold uppercase tracking-wide text-white">
          <Siren size={12} /> Major incident
        </span>
        <span className="text-[12px] text-red-900">
          Declared by {major.declared_by || "—"}{major.declared_at ? ` · ${fmtDateTime(major.declared_at)}` : ""}
        </span>
        {canManage && (
          <button onClick={() => { setComms(major.comms_owner || ""); setBridge(major.bridge_url || ""); setForm((v) => !v); }}
            className="ml-auto text-[12px] font-semibold text-red-700 hover:underline">Edit</button>
        )}
      </div>
      <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-[12.5px] text-red-900">
        <span>Comms owner: <strong>{major.comms_owner || "—"}</strong></span>
        {bridgeUrl && (
          <a href={bridgeUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-semibold hover:underline">
            <ExternalLink size={12} /> Join bridge / war room
          </a>
        )}
      </div>
      {form && declareForm}

      <div className="mt-3 text-[11px] font-semibold uppercase tracking-wide text-red-800">Linked incidents ({kids.length})</div>
      <ul className="mt-1 space-y-1">
        {kids.map((c) => (
          <li key={c.name} className="flex items-center gap-2 text-[12.5px]">
            <Link href={`/helpdesk/tickets/${encodeURIComponent(c.name)}`} className="font-mono text-[11.5px] text-[#005B96] hover:underline">#{c.name}</Link>
            <span className="min-w-0 flex-1 truncate text-slate-700">{c.subject}</span>
            <span className="shrink-0 text-[11px] text-slate-500">{c.status || "—"}{c.agent ? ` · ${c.agent}` : ""}</span>
            {canManage && (
              <button aria-label={`Unlink #${c.name}`} title="Unlink" disabled={busy}
                onClick={() => call("delete", `/children/${encodeURIComponent(c.name)}`, undefined, () => `Unlinked #${c.name}.`)}
                className="shrink-0 text-slate-400 hover:text-red-600"><X size={13} /></button>
            )}
          </li>
        ))}
      </ul>

      {canManage && (
        <>
          <div className="mt-2 flex gap-2">
            <Input aria-label="Incident numbers to link" placeholder="Link incidents, e.g. 112, 118" value={ids} onChange={(e) => setIds(e.target.value)} />
            <Btn busy={busy} disabled={!ids.trim()} onClick={async () => {
              const ticket_ids = ids.split(/[\s,#]+/).map(Number).filter((n) => Number.isInteger(n) && n > 0);
              if (!ticket_ids.length) return setNote("Enter incident numbers.");
              const ok = await call("post", "/children", { ticket_ids }, (d) =>
                `Linked ${d?.linked?.length || 0}.` + (d?.skipped?.length ? ` Skipped ${d.skipped.map((s: any) => `#${s.name} (${s.error})`).join(", ")}.` : ""));
              if (ok) setIds("");
            }}>Link</Btn>
          </div>

          <div className="mt-3">
            <RichEditor ariaLabel="Major incident update" placeholder="Post an update for everyone affected…" value={msg}
              maxChars={5000} onChange={setMsg} compact minHeight={70} />
            <div className="mt-1.5"><AiSuggest form="major_update" ticket={t.name} text={{ message: plainText(msg) }} fields={{ message: [plainText(msg), (v: string) => setMsg(asHtml(v))] }} /></div>
            <div className="mt-1.5 flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-2 text-[12px] text-slate-600">
                <input type="checkbox" checked={fanOut} onChange={(e) => setFanOut(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
                Also reply to the {kids.length} linked ticket(s) (emails their requesters)
              </label>
              <Btn variant="primary" className="ml-auto !bg-[#005B96] !text-white" icon={<Megaphone size={14} />} busy={busy} disabled={!msg.trim()}
                onClick={async () => {
                  const ok = await call("post", "/update", { message: msg, notify_children: fanOut },
                    (d) => `Update posted${d?.replied ? ` and sent to ${d.replied} linked ticket(s)` : ""}.`);
                  if (ok) setMsg("");
                }}>Post update</Btn>
            </div>
          </div>

          {majorResolved && open.length > 0 && (
            <div className="mt-3 rounded-lg border border-emerald-200 bg-white px-3 py-2">
              <Btn busy={busy} onClick={() => call("post", "/resolve-children", { notify_requester: true }, (d) => {
                const rs: any[] = d?.results || [];
                setResults(rs);
                return `Resolved ${rs.filter((r) => r.ok).length} of ${rs.length} linked ticket(s).`;
              })}>Resolve {open.length} linked ticket(s) with the same resolution</Btn>
            </div>
          )}
          {results && results.some((r) => !r.ok) && (
            <ul className="mt-2 space-y-0.5 text-[12px] text-amber-800">
              {results.filter((r) => !r.ok).map((r) => <li key={r.name}>#{r.name} not resolved: {r.error}</li>)}
            </ul>
          )}
        </>
      )}
      {note && <p className="mt-2 text-[12px] text-slate-600">{note}</p>}
    </div>
  );
}
