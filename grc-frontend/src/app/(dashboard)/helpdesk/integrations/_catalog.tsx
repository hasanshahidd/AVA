"use client";

/**
 * Integrations → Connectors: every connector in the backend registry (GET /connectors/providers,
 * grc/modules/connectors/registry.py) as a searchable card grid, grouped by category with counts,
 * each with its status from the tenant's saved connections (GET /connectors). A card opens the
 * connection drawer at ?open=<provider> (Back closes it): saved connections with Test / Sync now /
 * Remove, and the set-up form built from the provider's own fields. Search, category and status are
 * in the URL. Same endpoints as Administration → Connectors, so both screens show the same state.
 * Private file: not a route.
 */
import { useMemo, useState } from "react";
import Link from "next/link";
import {
  Activity, ArrowLeftRight, Boxes, CheckCircle2, Cpu, ExternalLink, Fingerprint, Globe, Mic, MessageSquare,
  Pencil, Plug, RefreshCw, Search, ShieldAlert, Ticket, Trash2, Users, XCircle, AlertTriangle, type LucideIcon,
} from "lucide-react";
import { useOpenParam, useQueryParam } from "@/lib/useQueryParam";
import { apiClient } from "@/lib/api";
import { Btn, Field, FormError, Input, Note, Select, Textarea, hdCall, useConfirmDelete } from "../_admin";
import { ErrorBanner, Loading, useHd } from "../_ui";
import { BoxLabel, Card, Drawer, EmptyCta, KpiStrip, KpiTile } from "../_kit";
import { fmtDateTime } from "../_dates";
import { CONNECTOR_CATEGORIES, INTEGRATIONS, categoryLabel, inSentence } from "../_subpages";
import { connectorState, validateConnector, type ConnState } from "./_connector_state";

type PField = { key: string; label: string; kind: string; required: boolean; placeholder?: string | null; help_text?: string | null; options?: { value: string; label: string }[]; is_credential: boolean };
type Provider = { provider: string; label: string; category: string; description: string; auth_method: string; beta: boolean; docs_url?: string | null; fields: PField[] };
type Conn = { id: number; provider: string; connection_name: string; console_url: string; status: string; is_active: boolean; last_sync_at: string | null; last_sync_status: string | null; consecutive_failures: number; provider_config: Record<string, unknown>; created_at: string | null };

export const CATEGORY_ICON: Record<string, LucideIcon> = {
  ticketing: Ticket, cmdb: Boxes, siem: Activity, edr: Cpu, identity: Fingerprint, directory: Users,
  collab: MessageSquare, transcribe: Mic, pentest: ShieldAlert, easm_source: Globe,
};
const AUTH_LABEL: Record<string, string> = {
  api_key: "API key", basic: "User name and password", oauth2: "Sign in with the vendor", client_credentials: "App credentials", token: "Access token",
};
const STATE: Record<ConnState, { label: string; cls: string; Icon: LucideIcon }> = {
  connected: { label: "Connected", cls: "bg-emerald-50 text-emerald-700", Icon: CheckCircle2 },
  attention: { label: "Needs attention", cls: "bg-amber-50 text-amber-800", Icon: AlertTriangle },
  not_connected: { label: "Not connected", cls: "bg-slate-100 text-slate-600", Icon: XCircle },
};
const CONN_STATUS: Record<string, string> = { connected: "Connected", error: "Failing", pending: "Not tested yet" };
const STATUS_KEYS = ["all", "connected", "attention", "not_connected"] as const;
type StatusKey = (typeof STATUS_KEYS)[number];

function StatePill({ s }: { s: ConnState }) {
  const { label, cls, Icon } = STATE[s];
  return <span className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${cls}`}><Icon size={12} /> {label}</span>;
}

export function ConnectorCatalog() {
  const cat = useHd<{ encryption_enabled: boolean; providers: Provider[] }>("/connectors/providers");
  const list = useHd<{ items: Conn[] }>("/connectors");
  const [q, setQ] = useQueryParam<string>("q", "", (v) => v.length <= 80);
  const [category, setCategory] = useQueryParam<string>("cat", "", (v) => CONNECTOR_CATEGORIES.some(([k]) => k === v));
  const [status, setStatus] = useQueryParam<StatusKey>("status", "all", STATUS_KEYS);
  const drawer = useOpenParam("open");

  const providers = cat.data?.providers || [];
  const byProvider = useMemo(() => {
    const m: Record<string, Conn[]> = {};
    (list.data?.items || []).forEach((c) => { (m[c.provider] ||= []).push(c); });
    return m;
  }, [list.data]);
  const stateOf = (p: Provider) => connectorState(byProvider[p.provider] || []);

  const needle = q.trim().toLowerCase();
  const inCat = providers.filter((p) => !category || p.category === category);
  const shown = inCat.filter((p) =>
    (status === "all" || stateOf(p) === status)
    && (!needle || [p.label, p.description, p.provider].some((v) => (v || "").toLowerCase().includes(needle))));
  const groups = CONNECTOR_CATEGORIES.map(([k, label]) => [k, label, shown.filter((p) => p.category === k)] as const)
    .filter(([, , items]) => items.length > 0);
  // a category the frontend does not know yet still shows (registry is the source of truth)
  const other = shown.filter((p) => !CONNECTOR_CATEGORIES.some(([k]) => k === p.category));

  const count = (s: ConnState) => inCat.filter((p) => stateOf(p) === s).length;
  const scope = category ? inSentence(categoryLabel(category)) : "all";
  const tileHref = (s: StatusKey) => {
    const sp = new URLSearchParams();
    if (category) sp.set("cat", category);
    if (s !== "all") sp.set("status", s);
    return `${INTEGRATIONS}/connectors${sp.toString() ? `?${sp}` : ""}`;
  };
  const openProvider = providers.find((p) => p.provider === drawer.id) || null;

  if (cat.error) return <ErrorBanner msg="Couldn't load the connector catalogue. Reload the page; if it keeps failing, ask an administrator to check the backend." />;
  if (!cat.data) return <Loading what="connectors" />; // a Refresh keeps the page (and an open drawer) mounted

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className="m-0 text-[15.5px] font-semibold">{category ? `${categoryLabel(category)} connectors` : "All connectors"}</h2>
          <p className="m-0 mt-0.5 text-[12.5px] text-[#64748B]">
            {category === "ticketing" ? "Ticketing tools the Help Desk can keep in step with, both ways. Connect one here, then turn on Two-way ITSM sync."
              : "Every tool CAIVA can connect to. Credentials are encrypted at rest; the same connections show in Administration → Connectors."}
          </p>
        </div>
        <Btn icon={<RefreshCw size={14} />} busy={list.loading} onClick={() => { cat.reload(); list.reload(); }}>Refresh</Btn>
      </div>
      {cat.data && !cat.data.encryption_enabled && (
        <Note>This server has no encryption key set (CONNECTOR_MASTER_KEY), so saved credentials are only encoded. Ask your administrator to set it before connecting a production tool.</Note>
      )}
      {list.error && <ErrorBanner msg="Couldn't load your saved connections, so every connector shows as not connected. Reload to try again." />}

      <KpiStrip>
        <KpiTile label="Connectors" value={inCat.length} sub={category ? categoryLabel(category) : `${CONNECTOR_CATEGORIES.length} categories`}
          hint={`Every ${scope === "all" ? "" : `${scope} `}connector. Shows all of them.`} href={tileHref("all")} />
        <KpiTile label="Connected" value={count("connected")} tone={count("connected") ? "good" : "default"} sub="working connections"
          hint="Connectors with a saved connection that last tested or synced fine. Shows exactly these." href={tileHref("connected")} />
        <KpiTile label="Needs attention" value={count("attention")} tone={count("attention") ? "bad" : "default"} sub="failing or never tested"
          hint="Connectors whose connection is failing or has not been tested yet. Shows exactly these." href={tileHref("attention")} />
        <KpiTile label="Not connected" value={count("not_connected")} sub="available to add"
          hint="Connectors with no saved connection yet. Shows exactly these." href={tileHref("not_connected")} />
      </KpiStrip>

      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-[#E2E5EC] bg-[#FAFBFD] p-2">
        <label className="relative min-w-[220px] flex-1">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
          <Input value={q} onChange={(e) => setQ(e.target.value.slice(0, 80), { replace: true })} placeholder="Search connectors, e.g. ServiceNow or Splunk" aria-label="Search connectors" className="!pl-8" />
        </label>
        <Select value={category} onChange={(e) => setCategory(e.target.value || null)} aria-label="Category" className="!w-52">
          <option value="">All categories</option>
          {CONNECTOR_CATEGORIES.filter(([k]) => providers.some((p) => p.category === k)).map(([k, l]) => (
            <option key={k} value={k}>{l} ({providers.filter((p) => p.category === k).length})</option>
          ))}
        </Select>
        <Select value={status} onChange={(e) => setStatus(e.target.value as StatusKey)} aria-label="Status" className="!w-44">
          <option value="all">Any status</option>
          <option value="connected">Connected</option>
          <option value="attention">Needs attention</option>
          <option value="not_connected">Not connected</option>
        </Select>
        {(q || category || status !== "all") && (
          <Btn variant="subtle" onClick={() => { setQ(null, { replace: true }); setCategory(null); setStatus(null); }}>Clear filters</Btn>
        )}
      </div>

      {shown.length === 0 ? (
        <EmptyCta icon={Plug} title="No connector matches these filters"
          hint={needle ? `Nothing is called or described as “${q.trim()}”${category ? ` in ${categoryLabel(category)}` : ""}.` : "No connector in this category has that status."}
          action={<Btn onClick={() => { setQ(null, { replace: true }); setStatus(null); }}>Clear search and status</Btn>} />
      ) : (
        [...groups, ...(other.length ? [["other", "Other", other] as const] : [])].map(([k, label, items]) => {
          const Icon = CATEGORY_ICON[k] || Plug;
          const on = items.filter((p) => stateOf(p) !== "not_connected").length;
          return (
            <Card key={k} title={`${label} · ${items.length}`}
              subtitle={on ? `${on} connected or set up` : "None connected yet"}
              actions={!category && k !== "other" ? <Link href={`${INTEGRATIONS}/connectors?cat=${k}`} className="text-[12px] font-semibold text-[#005B96] hover:underline">Only {inSentence(label)}</Link> : undefined}>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-3">
                {items.map((p) => {
                  const s = stateOf(p);
                  const n = (byProvider[p.provider] || []).length;
                  return (
                    <button key={p.provider} type="button" onClick={() => drawer.open(p.provider)}
                      title={`${p.label}: ${p.description}`}
                      className="flex cursor-pointer flex-col gap-1.5 rounded-xl border border-[#E2E5EC] bg-white p-3 text-left transition hover:border-[#005B96] hover:shadow-sm">
                      <div className="flex items-start gap-2.5">
                        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[#005B96]/10 text-[#005B96]"><Icon size={16} /></span>
                        <div className="min-w-0 flex-1">
                          <div className="text-[13px] font-semibold leading-snug text-[#0F172A]">{p.label}{p.beta && <span className="ml-1.5 rounded bg-amber-100 px-1 text-[10px] font-semibold text-amber-700">Beta</span>}</div>
                          <div className="text-[11.5px] text-[#64748B]">{AUTH_LABEL[p.auth_method] || "Credentials"}</div>
                        </div>
                      </div>
                      <p className="m-0 line-clamp-2 text-[12px] leading-snug text-[#475569]">{p.description}</p>
                      <div className="mt-auto flex items-center justify-between gap-2">
                        <StatePill s={s} />
                        <span className="text-[11.5px] font-semibold text-[#005B96]">{n ? `${n} connection${n === 1 ? "" : "s"} · Manage` : "Connect"}</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            </Card>
          );
        })
      )}

      {/* wait for the saved connections, or a deep link would open on "New" and invite a duplicate */}
      {openProvider && list.data && (
        <ConnectionDrawer provider={openProvider} conns={byProvider[openProvider.provider] || []}
          onClose={drawer.close} onChanged={list.reload} />
      )}
    </div>
  );
}

// ── connection drawer ───────────────────────────────────────────────────────
function ConnectionDrawer({ provider, conns, onClose, onChanged }: { provider: Provider; conns: Conn[]; onClose: () => void; onChanged: () => void }) {
  const [editing, setEditing] = useState<Conn | "new" | null>(conns.length ? null : "new");
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const del = useConfirmDelete();

  const run = async (key: string, fn: () => Promise<{ ok: boolean; data?: any; error?: string }>, done: (d: any) => string, fail: string) => {
    setBusy(key); setMsg(null);
    const r = await fn();
    setBusy(null);
    setMsg(r.ok ? { ok: true, text: done(r.data) } : { ok: false, text: r.error || fail });
    onChanged();
  };

  return (
    <Drawer title={provider.label} subtitle={`${categoryLabel(provider.category)} · ${AUTH_LABEL[provider.auth_method] || "Credentials"}`} onClose={onClose}
      footer={<Btn onClick={onClose}>Close</Btn>}>
      <div className="flex flex-col gap-4">
        <p className="m-0 text-[12.5px] text-[#475569]">{provider.description}</p>
        {provider.docs_url && /^https:\/\//.test(provider.docs_url) && (
          <a href={provider.docs_url} target="_blank" rel="noopener noreferrer" className="inline-flex w-fit items-center gap-1 text-[12.5px] font-semibold text-[#005B96] hover:underline">
            Vendor set-up guide <ExternalLink size={13} />
          </a>
        )}
        {msg && <div role="status" className={`rounded-lg border px-3 py-2 text-[12.5px] ${msg.ok ? "border-emerald-200 bg-emerald-50 text-emerald-700" : "border-rose-200 bg-rose-50 text-rose-700"}`}>{msg.text}</div>}

        <div>
          <BoxLabel>Saved connections</BoxLabel>
          {conns.length === 0 ? <p className="m-0 text-[12.5px] text-[#64748B]">None yet. Fill in the form below to connect {provider.label}.</p> : (
            <ul className="m-0 flex list-none flex-col gap-2 p-0">
              {conns.map((c) => {
                const s = connectorState([c]);
                return (
                  <li key={c.id} className="rounded-lg border border-[#E2E5EC] p-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="text-[13px] font-semibold text-[#0F172A]">{c.connection_name}</div>
                        <div className="text-[11.5px] text-[#64748B]">
                          {CONN_STATUS[c.status] || "Status unknown"}{!c.is_active && " · paused"}
                          {" · "}{c.last_sync_at ? `last sync ${fmtDateTime(c.last_sync_at)}` : "never synced"}
                          {c.consecutive_failures > 0 && ` · ${c.consecutive_failures} failed sync${c.consecutive_failures === 1 ? "" : "s"} in a row`}
                        </div>
                        {c.console_url && <div className="break-all text-[11.5px] text-[#94A3B8]">{c.console_url}</div>}
                      </div>
                      <StatePill s={s} />
                    </div>
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      <Btn busy={busy === `t${c.id}`} disabled={!!busy} onClick={() => run(`t${c.id}`, () => hdCall("post", `/connectors/${c.id}/test`),
                        (d) => (d?.success ? `Connection works${d?.server_version ? ` (${d.server_version})` : ""}.` : `The test failed: ${d?.message || "no reason given"}.`), "The test did not run. Please try again.")}>Test</Btn>
                      <Btn busy={busy === `s${c.id}`} disabled={!!busy} onClick={() => run(`s${c.id}`, () => hdCall("post", `/connectors/${c.id}/sync`),
                        () => "Sync started. Results show here when it finishes.", "The sync did not start. Please try again.")}>Sync now</Btn>
                      <Btn icon={<Pencil size={13} />} disabled={!!busy} onClick={() => setEditing(c)}>Edit</Btn>
                      <Btn variant="danger" icon={<Trash2 size={13} />} busy={del.pending === String(c.id)} disabled={!!busy}
                        onClick={() => del.run(String(c.id), c.connection_name, () => hdCall("delete", `/connectors/${c.id}`), () => { setEditing(null); onChanged(); })}>Remove</Btn>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
          {editing === null && (
            <div className="mt-2"><Btn variant="primary" icon={<Plug size={14} />} onClick={() => setEditing("new")}>Add {conns.length ? "another" : "a"} connection</Btn></div>
          )}
        </div>

        {editing !== null && (
          <ConnectionForm key={editing === "new" ? "new" : editing.id} provider={provider} existing={editing === "new" ? null : editing}
            onCancel={() => setEditing(null)}
            onSaved={(text, ok) => { setMsg({ ok, text }); setEditing(null); onChanged(); }} />
        )}

        {provider.category === "ticketing" && (
          <Link href={`${INTEGRATIONS}/itsm-sync`} className="inline-flex w-fit items-center gap-1.5 text-[12.5px] font-semibold text-[#005B96] hover:underline">
            <ArrowLeftRight size={14} /> Set up two-way ticket sync for a connection
          </Link>
        )}
      </div>
    </Drawer>
  );
}

function ConnectionForm({ provider, existing, onCancel, onSaved }: {
  provider: Provider; existing: Conn | null; onCancel: () => void; onSaved: (text: string, ok: boolean) => void;
}) {
  const [name, setName] = useState(existing?.connection_name || `${provider.label} (primary)`);
  // config values round-trip; credentials never come back from the API
  const [initial] = useState<Record<string, string>>(() => {
    const f: Record<string, string> = {};
    if (existing?.console_url) f.console_url = existing.console_url;
    Object.entries(existing?.provider_config || {}).forEach(([k, v]) => { if (!k.startsWith("_")) f[k] = typeof v === "string" ? v : JSON.stringify(v); });
    return f;
  });
  const [fields, setFields] = useState<Record<string, string>>(initial);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: string, v: string) => setFields((x) => ({ ...x, [k]: v }));

  const save = async () => {
    const problem = validateConnector(provider.fields, name, fields, !!existing);
    if (problem) { setErr(problem); return; }
    setBusy(true); setErr(null);
    // create: filled-in values plus every toggle (unticked = ""); edit: only what changed, and never a blank
    // credential, so saved secrets and untouched (possibly non-text) config stay exactly as they are
    const secret = new Set(provider.fields.filter((f) => f.is_credential).map((f) => f.key));
    const sent = existing
      ? Object.fromEntries(Object.entries(fields).filter(([k, v]) => v !== (initial[k] ?? "") && !(v === "" && secret.has(k))))
      : { ...Object.fromEntries(provider.fields.filter((f) => f.kind === "toggle").map((f) => [f.key, ""])),
          ...Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== "")) };
    const body = { connection_name: name.trim(), console_url: sent.console_url || undefined, fields: sent };
    const r = existing ? await hdCall("patch", `/connectors/${existing.id}`, body) : await hdCall("post", "/connectors", { provider: provider.provider, ...body });
    if (!r.ok) { setBusy(false); setErr(r.error || "The connection was not saved. Check the values and try again."); return; }
    let consent = "";
    if (!existing && provider.auth_method === "oauth2" && r.data?.connection?.id) {
      // the vendor's consent screen, in a new window; only ever an https address from our backend
      try {
        const o = await apiClient.get("/connectors/oauth/start", { params: { provider: provider.provider, connector_id: r.data.connection.id } });
        const url = String(o.data?.authorize_url || "");
        if (/^https:\/\//.test(url)) window.open(url, "_blank", "noopener,width=720,height=820");
        consent = " Sign in to the vendor in the window that opened to finish.";
      } catch {
        consent = " The vendor sign-in could not start; open this connector in Administration → Connectors to finish.";
      }
    }
    setBusy(false);
    if (existing) { onSaved(`${name.trim()} saved.`, true); return; }
    const t = r.data?.test_result;
    if (consent) { onSaved(`${name.trim()} is saved.${consent}`, true); return; }
    onSaved(t?.success ? `${name.trim()} is connected: the connection test passed.` : `${name.trim()} is saved, but the connection test failed: ${t?.message || "no reason given"}. Check the values and press Test.`, !!t?.success);
  };

  return (
    <div className="rounded-xl border border-[#E2E5EC] bg-[#FAFBFD] p-3.5">
      <BoxLabel>{existing ? `Edit ${existing.connection_name}` : "New connection"}</BoxLabel>
      <FormError msg={err} />
      <div className="flex flex-col gap-3">
        <Field label="Connection name" required hint="A label for this connection, e.g. Production or Test.">
          <Input value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
        </Field>
        {provider.fields.map((f) => {
          const label = f.label + (f.is_credential ? (existing ? " (leave blank to keep the saved value)" : " (stored encrypted)") : "");
          const required = f.required && !(existing && f.is_credential);
          const v = fields[f.key] || "";
          return (
            <Field key={f.key} label={label} required={required} hint={f.help_text || undefined}>
              {f.kind === "toggle" ? (
                <label className="inline-flex items-center gap-2 text-[13px]">
                  <input type="checkbox" checked={v === "true"} onChange={(e) => set(f.key, e.target.checked ? "true" : "")} /> {f.placeholder || "On"}
                </label>
              ) : f.kind === "select" ? (
                <Select value={v} onChange={(e) => set(f.key, e.target.value)}>
                  <option value="">Choose…</option>
                  {(f.options || []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                </Select>
              ) : f.kind === "textarea" ? (
                <Textarea value={v} onChange={(e) => set(f.key, e.target.value)} placeholder={f.placeholder || undefined} rows={3} />
              ) : (
                <Input type={f.kind === "password" ? "password" : f.kind === "url" ? "url" : "text"} autoComplete={f.kind === "password" ? "new-password" : "off"}
                  value={v} onChange={(e) => set(f.key, e.target.value)} placeholder={f.placeholder || undefined} />
              )}
            </Field>
          );
        })}
        {provider.auth_method === "oauth2" && !existing && (
          <Note>After you save, {provider.label}&apos;s sign-in screen opens in a new window so you can give CAIVA access.</Note>
        )}
        <div className="flex justify-end gap-2">
          <Btn onClick={onCancel} disabled={busy}>Cancel</Btn>
          <Btn variant="primary" busy={busy} onClick={save}>{existing ? "Save changes" : "Connect and test"}</Btn>
        </div>
      </div>
    </div>
  );
}
