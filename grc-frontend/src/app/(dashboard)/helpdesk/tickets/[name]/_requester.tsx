"use client";

/** r14 (prod #82: "requester and customer are empty boxes and can't be picked"): the ticket's Requester as a
 *  searchable people picker (workspace sign-ins + contacts, GET /helpdesk/contacts/requesters), showing who raised
 *  it until someone picks another; and the Customer picker, suggested from the requester's email. Saving goes
 *  through the ticket's own update (contact / customer_id). Private file: not a route. */
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Search } from "lucide-react";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";
import { apiClient } from "@/lib/api";
import { Avatar, useEscapeClose, useHd } from "../../_ui";

type Person = { email: string; name: string; kind: "user" | "contact" };
type Act = (path: string, body: any, ok: string) => Promise<boolean>;

export function RequesterPicker({ t, canEdit, act }: { t: any; canEdit: boolean; act: Act }) {
  const current: string = t.contact || t.raised_by || "";
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [people, setPeople] = useState<Person[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const h = setTimeout(async () => {
      try {
        const r = await apiClient.get(`/helpdesk/contacts/requesters${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ""}`);
        setPeople(r.data?.people || []); setErr(null);
      } catch { setErr("Couldn't load people. Try again."); }
    }, 200);
    return () => clearTimeout(h);
  }, [q, open]);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);
  useEscapeClose(open, useCallback(() => setOpen(false), []));
  const label = people.find((p) => p.email.toLowerCase() === current.toLowerCase())?.name || current;
  const pick = (p: Person) => { setOpen(false); setQ(""); if (p.email !== current) void act("update", { contact: p.email }, `Requester set to ${p.name}.`); };
  return (
    <div ref={ref} className="relative">
      <button type="button" disabled={!canEdit} onClick={() => setOpen((v) => !v)} title={current || "Pick the requester"}
        className="flex w-full items-center gap-1.5 rounded border border-slate-200 bg-white px-2 py-1 text-left text-[12.5px] hover:border-slate-300 disabled:cursor-default disabled:bg-slate-50">
        {current ? <><Avatar name={label} size={20} /><span className="min-w-0 truncate text-slate-800">{label}</span></>
          : <span className="text-slate-400">{canEdit ? "Pick a person…" : "Not recorded"}</span>}
      </button>
      {open && (
        <div className="absolute right-0 top-full z-40 mt-1 w-64 rounded-xl border border-slate-200 bg-white p-1.5 shadow-lg">
          <label className="flex items-center gap-1.5 rounded-md border border-slate-200 px-2 py-1">
            <Search size={13} className="text-slate-400" />
            <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name or email" aria-label="Search people"
              className="w-full bg-transparent text-[12.5px] outline-none" />
          </label>
          <ul className="m-0 mt-1 max-h-60 list-none overflow-y-auto p-0">
            {people.map((p) => (
              <li key={p.email}>
                <button type="button" onClick={() => pick(p)} className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-slate-50">
                  <Avatar name={p.name} size={22} />
                  <span className="min-w-0 flex-1"><span className="block truncate text-[12.5px] text-slate-800">{p.name}</span>
                    <span className="block truncate text-[11px] text-slate-400">{p.email}{p.kind === "contact" ? " · contact" : ""}</span></span>
                </button>
              </li>
            ))}
            {!people.length && <li className="px-2 py-2 text-[12px] text-slate-400">{err || "Nobody matches."}</li>}
          </ul>
        </div>
      )}
    </div>
  );
}

/** Customer picker; with none set, the customer the requester belongs to (member email or domain) is suggested. */
export function CustomerPicker({ t, canEdit, act }: { t: any; canEdit: boolean; act: Act }) {
  const { data } = useHd<any>("/helpdesk/customers");
  const customers: any[] = data?.customers || [];
  if (data && !customers.length) {
    return <span className="text-[12px] text-slate-400">No customers yet · <Link href="/helpdesk/customers" className="font-medium text-[var(--color-base)] hover:underline">Add one</Link></span>;
  }
  const email = String(t.contact || t.raised_by || "").toLowerCase();
  const domain = email.split("@")[1] || "";
  const suggested = !t.customer_id && email ? customers.find((c) => (c.contacts || []).some((m: any) => (m.email_id || "").toLowerCase() === email)
    || (!!domain && (c.domain || "").toLowerCase() === domain)) : null;
  return (
    <ComboBoxInput ariaLabel="Customer" value={t.customer_id ? String(t.customer_id) : ""} allowCustom={false} displayLabelInsteadOfValue
      disabled={!canEdit} placeholder={suggested ? `Suggested: ${suggested.customer_name}` : "Search customers…"}
      options={customers.map((c) => ({ value: String(c.name), label: c.customer_name || c.name }))}
      onChange={(v) => act("update", { customer_id: v ? Number(v) : null }, v ? "Customer updated." : "Customer cleared.")} />
  );
}
