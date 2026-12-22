'use client';

/** "Agent tools (MCP)" tab: remote MCP servers your apps reach through the gateway with their CAIVA key, which key
 *  may use which server and which of its tools (new tools stay off until ticked), and every tool call. Refused
 *  servers and tools are also counted under Activity → Request log → Refused. Private file. */
import { useEffect, useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, Plus, RefreshCw, Trash2 } from 'lucide-react';
import apiClient from '@/lib/api';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { confirmDialog } from '../../helpdesk/_confirm';
import { errText, gatewayBaseUrl, type Range } from './_api';
import { Machine } from './_parts';
import { DecisionChip, Empty, Failed, Loading, Segmented, StatusChip, TD, TH, btn, input, label, ms, primary, when } from '@/components/ai/ui';

type Tool = { name: string; description: string };
type Server = {
  id: number; name: string; url: string; description: string | null; auth_header: string | null; auth_set: boolean;
  auth_hint: string | null; allow_private_network: boolean; enabled: boolean; tools: Tool[]; tools_at: string | null;
  tools_error: string | null; path: string;
};
type KeyRow = { id: number; name: string; prefix: string; status: 'active' | 'revoked' | 'expired' };
type Grant = { key_id: number; server_id: number; allowed_tools: string[] };
type Listing = { servers: Server[]; keys: KeyRow[]; grants: Grant[]; can_edit: boolean };
type Outcome = 'allowed' | 'refused' | 'blocked' | 'error';
type Hit = { stage: string; guardrail: string; action: string; detail: string; count: number };
type Call = {
  id: number; request_id: string; created_at: string; key_id: number | null; key_name: string | null; server_name: string | null;
  tool: string | null; client_ip: string | null; host: { id: number; name: string | null } | null; machine: string | null;
  outcome: Outcome; reason: string | null; latency_ms: number | null; guardrail_hits: Hit[];
};
type CallDetail = Call & { arguments?: unknown; result?: unknown; content_status: 'available' | 'not_captured' | 'restricted' };
type ServerBody = {
  name: string; url: string; description: string | null; auth_header: string | null; auth_value: string | null; clear_auth: boolean;
  allow_private_network: boolean; enabled: boolean;
};

const KEY = ['ai-gateway', 'mcp'] as const;
const PAGE_SIZE = 25;
const OUTCOME: Record<Outcome, { label: string; c: string; bg: string }> = {
  allowed: { label: 'Allowed', c: T.success, bg: '#ECFDF5' }, refused: { label: 'Refused', c: '#B91C1C', bg: '#FEF2F2' },
  blocked: { label: 'Blocked', c: '#9A3412', bg: '#FFF1E7' }, error: { label: 'Error', c: T.danger, bg: '#FEF2F2' },
};
const getListing = async () => (await apiClient.get<Listing>('/ai-gateway/mcp-servers')).data;
const mcpUrl = (name: string) => gatewayBaseUrl().replace(/\/v1$/, `/mcp/${name}`);

export function McpTab() {
  const q = useQuery({ queryKey: KEY, queryFn: getListing });
  const d = q.data;
  return (
    <div className="flex flex-col gap-4 pb-4" data-gateway-mcp>
      <Box title="How apps connect" data-mcp-howto>
        <div className="flex flex-col gap-1.5 px-4 py-3 text-[12.5px]" style={{ color: T.ink2 }}>
          <p>An AI app or agent connects to a server below at <code className="font-mono text-[12px]">{mcpUrl('<server name>')}</code> with its CAIVA key in <code className="font-mono text-[12px]">Authorization: Bearer cvk_…</code>. CAIVA adds the server&apos;s own credential, so apps never hold it.</p>
          <p>A key sees only the tools ticked for it. Tool inputs and results pass the AI guardrails (passwords, keys, personal data, prompt attacks hidden in results), and every tool call is listed below.</p>
          <p style={{ color: T.muted }}>Only remote servers (MCP &quot;Streamable HTTP&quot;) can go through the gateway. Local MCP servers that run as a program on the PC (&quot;stdio&quot;) have no address to route, so they cannot be proxied: they stay listed as found on PCs in AI Observability. Older servers that only speak the 2024 &quot;HTTP + SSE&quot; transport are not supported.</p>
        </div>
      </Box>
      {q.isError ? <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />
        : !d ? <Loading what="the MCP servers" />
          : <><Servers d={d} /><Access d={d} /></>}
      <Calls servers={d?.servers ?? []} />
    </div>
  );
}

// ─── servers ─────────────────────────────────────────────────────────────────

const blank: ServerBody = { name: '', url: '', description: null, auth_header: 'Authorization', auth_value: null, clear_auth: false, allow_private_network: false, enabled: true };

function Servers({ d }: { d: Listing }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<Server | 'new' | null>(null);
  const done = () => qc.invalidateQueries({ queryKey: KEY });
  const refresh = useMutation({ mutationFn: async (id: number) => (await apiClient.post(`/ai-gateway/mcp-servers/${id}/refresh`)).data, onSettled: done });
  const remove = useMutation({ mutationFn: async (id: number) => (await apiClient.delete(`/ai-gateway/mcp-servers/${id}`)).data, onSuccess: done });
  const askRemove = async (s: Server) => {
    if (await confirmDialog({ title: 'Remove MCP server', danger: true, confirmLabel: 'Remove',
      message: `Apps can no longer reach ${s.name} through the gateway, and every key loses its access to it. Its past tool calls stay in the list below.` }))
      remove.mutate(s.id);
  };
  return (
    <Box title="MCP servers" data-mcp-servers sub={d.can_edit ? undefined : 'Only administrators add or change servers.'}
      right={d.can_edit && editing === null && (
        <button type="button" className={primary} style={{ background: T.base }} onClick={() => setEditing('new')} data-mcp-add>
          <Plus size={14} aria-hidden /> Add MCP server
        </button>
      )}>
      {(refresh.error || remove.error) && <div className="p-3"><Failed message={errText(refresh.error ?? remove.error)} /></div>}
      {editing && <ServerForm s={editing === 'new' ? null : editing} onDone={() => { setEditing(null); done(); }} />}
      {!d.servers.length ? (
        <Empty title="No MCP servers yet.">Add a remote MCP server (its https address and, if it needs one, its credential). Then tick which keys may use which of its tools.</Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className={`w-full min-w-[900px] table-fixed border-collapse ${DENSE}`}>
            <colgroup><col style={{ width: '18%' }} /><col /><col style={{ width: 150 }} /><col style={{ width: 170 }} /><col style={{ width: 80 }} />{d.can_edit && <col style={{ width: 210 }} />}</colgroup>
            <thead><tr><th className={TH}>Name</th><th className={TH}>Address</th><th className={TH}>Credential</th><th className={TH}>Tools</th><th className={TH}>On</th>{d.can_edit && <th className={TH}><span className="sr-only">Actions</span></th>}</tr></thead>
            <tbody>
              {d.servers.map((s) => (
                <tr key={s.id} className="border-b border-[#EEF1F4] last:border-0" data-mcp-server={s.name}>
                  <td className={`${TD} truncate`}><span className="font-semibold" style={{ color: T.text }}>{s.name}</span>{s.description && <span className="block truncate text-[11px]" style={{ color: T.muted }}>{s.description}</span>}</td>
                  <td className={`${TD} truncate font-mono text-[11px]`} title={s.url}>{s.url}<span className="block truncate" style={{ color: T.muted }} title="The address apps use">→ {mcpUrl(s.name)}</span></td>
                  <td className={TD}>{s.auth_set ? <span>{s.auth_header} <span style={{ color: T.muted }}>…{s.auth_hint ?? '****'}</span></span> : <span style={{ color: T.muted }}>none</span>}</td>
                  <td className={TD}>
                    {s.tools_error ? <span style={{ color: T.danger }} title={s.tools_error}>Could not read</span>
                      : s.tools_at ? <span>{s.tools.length} tool{s.tools.length === 1 ? '' : 's'}<span className="block text-[11px]" style={{ color: T.muted }}>read {when(s.tools_at)}</span></span>
                        : <span style={{ color: T.muted }}>not read yet</span>}
                  </td>
                  <td className={TD}>{s.enabled ? 'Yes' : <span style={{ color: T.muted }}>Off</span>}</td>
                  {d.can_edit && (
                    <td className={`${TD} text-right`}>
                      <span className="inline-flex gap-1">
                        <button type="button" className={`${btn} inline-flex items-center gap-1`} style={{ borderColor: T.border }} disabled={refresh.isPending}
                          onClick={() => refresh.mutate(s.id)} title="Connect now and read its tool list" data-mcp-refresh>
                          <RefreshCw size={12} aria-hidden className={refresh.isPending && refresh.variables === s.id ? 'animate-spin' : ''} /> Tools
                        </button>
                        <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => setEditing(s)}>Edit</button>
                        <button type="button" className={btn} style={{ borderColor: '#FECACA', color: T.danger }} onClick={() => askRemove(s)} aria-label={`Remove ${s.name}`}><Trash2 size={13} aria-hidden /></button>
                      </span>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Box>
  );
}

function ServerForm({ s, onDone }: { s: Server | null; onDone: () => void }) {
  const [f, setF] = useState<ServerBody>(s ? { name: s.name, url: s.url, description: s.description, auth_header: s.auth_header ?? 'Authorization', auth_value: null, clear_auth: false, allow_private_network: s.allow_private_network, enabled: s.enabled } : blank);
  const save = useMutation({
    mutationFn: async () => (s ? apiClient.put(`/ai-gateway/mcp-servers/${s.id}`, f) : apiClient.post('/ai-gateway/mcp-servers', f)),
    onSuccess: onDone,
  });
  const set = (k: keyof ServerBody, v: ServerBody[keyof ServerBody]) => setF({ ...f, [k]: v });
  return (
    <form className="flex flex-col gap-3 border-b px-4 py-4" style={{ borderColor: T.border, background: '#FBFCFE' }} data-mcp-form
      onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      {save.isError && <Failed message={errText(save.error)} />}
      <div className="grid gap-3 lg:grid-cols-2">
        <label className={label} style={{ color: T.text }}>Name (becomes the address apps use)
          <input className={input} required maxLength={64} pattern="[a-z0-9][a-z0-9_\-]*" value={f.name} onChange={(e) => set('name', e.target.value.toLowerCase())} placeholder="files" />
        </label>
        <label className={label} style={{ color: T.text }}>Server address (Streamable HTTP endpoint)
          <input className={input} required maxLength={500} value={f.url} onChange={(e) => set('url', e.target.value)} placeholder="https://mcp.example.com/mcp" />
        </label>
        <label className={label} style={{ color: T.text }}>Credential header
          <input className={input} maxLength={64} value={f.auth_header ?? ''} onChange={(e) => set('auth_header', e.target.value || null)} placeholder="Authorization" />
        </label>
        <label className={label} style={{ color: T.text }}>
          Credential value {s?.auth_set && <span className="font-normal" style={{ color: T.muted }}>(saved, ends …{s.auth_hint ?? '****'}; leave empty to keep it)</span>}
          <input className={input} type="password" autoComplete="off" maxLength={4000} value={f.auth_value ?? ''} onChange={(e) => set('auth_value', e.target.value || null)} placeholder="Bearer …" />
        </label>
        <label className={`${label} lg:col-span-2`} style={{ color: T.text }}>Description
          <input className={input} maxLength={300} value={f.description ?? ''} onChange={(e) => set('description', e.target.value || null)} />
        </label>
      </div>
      <p className="text-[11.5px]" style={{ color: T.muted }}>The credential is stored encrypted and only for this address: changing the address or header drops it unless you enter it again.</p>
      <div className="flex flex-wrap gap-4 text-[12.5px]" style={{ color: T.text }}>
        <label className="inline-flex items-center gap-2"><input type="checkbox" className={focusRing} checked={f.allow_private_network} onChange={(e) => set('allow_private_network', e.target.checked)} /> Server is on our private network (allows http:// and internal addresses)</label>
        <label className="inline-flex items-center gap-2"><input type="checkbox" className={focusRing} checked={f.enabled} onChange={(e) => set('enabled', e.target.checked)} /> On</label>
        {s?.auth_set && <label className="inline-flex items-center gap-2"><input type="checkbox" className={focusRing} checked={f.clear_auth} onChange={(e) => set('clear_auth', e.target.checked)} /> Remove the saved credential</label>}
      </div>
      <div className="flex justify-end gap-2">
        <button type="button" className={btn} style={{ borderColor: T.border }} onClick={onDone}>Cancel</button>
        <button type="submit" className={primary} style={{ background: T.base }} disabled={save.isPending}>{s ? 'Save server' : 'Add server'}</button>
      </div>
    </form>
  );
}

// ─── which key may use which tools ───────────────────────────────────────────

function Access({ d }: { d: Listing }) {
  const [serverId, setServerId] = useState<number | null>(d.servers[0]?.id ?? null);
  useEffect(() => { if (!d.servers.some((s) => s.id === serverId)) setServerId(d.servers[0]?.id ?? null); }, [d.servers, serverId]);
  const server = d.servers.find((s) => s.id === serverId);
  const keys = d.keys.filter((k) => k.status === 'active');
  return (
    <Box title="Which keys may use which tools" data-mcp-access
      sub="A key reaches a server only when it is switched on here, and only the ticked tools. A tool the server adds later stays off until you tick it."
      right={d.servers.length > 1 && (
        <select aria-label="MCP server" value={serverId ?? ''} onChange={(e) => setServerId(Number(e.target.value))}
          className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }}>
          {d.servers.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      )}>
      {!server ? <Empty title="Add an MCP server first." />
        : !keys.length ? <Empty title="No active keys.">Create a key under CAIVA&apos;s own model or Your own AI account, then give it tools here.</Empty>
          : !server.tools.length ? <Empty title={`No tools read from ${server.name} yet.`}>Press &quot;Tools&quot; on the server to read its tool list. It is also refreshed whenever an app lists the tools through the gateway.</Empty>
            : <div className="divide-y" style={{ borderColor: T.border }}>
              {keys.map((k) => <KeyTools key={`${server.id}-${k.id}`} server={server} k={k} canEdit={d.can_edit}
                grant={d.grants.find((g) => g.key_id === k.id && g.server_id === server.id) ?? null} />)}
            </div>}
    </Box>
  );
}

function KeyTools({ server, k, grant, canEdit }: { server: Server; k: KeyRow; grant: Grant | null; canEdit: boolean }) {
  const qc = useQueryClient();
  const [on, setOn] = useState(!!grant);
  const [ticked, setTicked] = useState<string[]>(grant?.allowed_tools ?? []);
  const save = useMutation({
    mutationFn: async () => (await apiClient.put(`/ai-gateway/mcp-servers/${server.id}/keys/${k.id}`, { enabled: on, allowed_tools: on ? ticked : [] })).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
  const dirty = on !== !!grant || (on && JSON.stringify([...ticked].sort()) !== JSON.stringify([...(grant?.allowed_tools ?? [])].sort()));
  const known = new Set(server.tools.map((t) => t.name));
  const gone = ticked.filter((t) => !known.has(t));
  return (
    <div className="flex flex-col gap-2 px-4 py-3" data-mcp-key={k.name}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label className={`inline-flex items-center gap-2 text-[13px] font-semibold ${canEdit ? 'cursor-pointer' : ''}`} style={{ color: T.text }}>
          <input type="checkbox" role="switch" className={focusRing} checked={on} disabled={!canEdit} onChange={(e) => setOn(e.target.checked)} />
          {k.name} <span className="font-mono text-[11px] font-normal" style={{ color: T.muted }}>{k.prefix}…</span> <StatusChip status={k.status} />
        </label>
        {canEdit && dirty && (
          <button type="button" className={primary} style={{ background: T.base }} disabled={save.isPending} onClick={() => save.mutate()}>Save</button>
        )}
      </div>
      {save.isError && <Failed message={errText(save.error)} />}
      {on && (
        <div className="flex flex-wrap gap-1.5 pl-6">
          {server.tools.map((t) => {
            const yes = ticked.includes(t.name);
            return (
              <label key={t.name} title={t.description || undefined}
                className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[12px] ${canEdit ? 'cursor-pointer' : ''}`}
                style={{ borderColor: yes ? T.base : T.border, color: yes ? T.base : T.ink2, background: yes ? '#F0F5FF' : '#fff' }}>
                <input type="checkbox" className={focusRing} checked={yes} disabled={!canEdit}
                  onChange={(e) => setTicked(e.target.checked ? [...ticked, t.name] : ticked.filter((x) => x !== t.name))} />
                <span className="font-mono">{t.name}</span>
              </label>
            );
          })}
          {gone.map((t) => <span key={t} className="rounded-md border px-2 py-0.5 font-mono text-[12px]" style={{ borderColor: T.border, color: T.muted }} title="Ticked, but the server no longer lists it">{t} (gone)</span>)}
          {!ticked.length && <span className="text-[12px]" style={{ color: T.muted }}>No tool ticked: the key can connect and list, but call nothing.</span>}
        </div>
      )}
    </div>
  );
}

// ─── tool calls ──────────────────────────────────────────────────────────────

function Calls({ servers }: { servers: Server[] }) {
  const [range, setRange] = useState<Range>('24h');
  const [outcome, setOutcome] = useState('');
  const [serverId, setServerId] = useState('');
  const [paging, setPaging] = useState({ base: '', page: 1 });
  const [open, setOpen] = useState<number | null>(null);
  const base = JSON.stringify({ range, outcome, serverId });
  const page = paging.base === base ? paging.page : 1;
  const params = { range, page, page_size: PAGE_SIZE, ...(outcome ? { outcome } : {}), ...(serverId ? { server_id: serverId } : {}) };
  const r = useQuery({
    queryKey: [...KEY, 'calls', params], placeholderData: keepPreviousData, refetchInterval: 60_000,
    queryFn: async () => (await apiClient.get<{ items: Call[]; total: number; can_read_content: boolean }>('/ai-gateway/mcp-servers/calls', { params })).data,
  });
  const d = r.data;
  const pages = d ? Math.max(1, Math.ceil(d.total / PAGE_SIZE)) : 1;
  const sel = `rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`;
  return (
    <Box title="Tool calls" data-mcp-calls sub="Every tools/call through the gateway: which key, from which PC, which tool, allowed or refused, and how long it took. Refused ones are also counted under Activity → Request log → Refused."
      right={(
        <div className="flex flex-wrap items-center gap-2">
          <Segmented label="Range" value={range} options={[{ value: '24h', label: '24h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }]} onChange={(v) => setRange(v)} />
          <select aria-label="Outcome" className={sel} style={{ borderColor: T.border }} value={outcome} onChange={(e) => setOutcome(e.target.value)}>
            <option value="">Outcome: all</option>
            {(Object.keys(OUTCOME) as Outcome[]).map((o) => <option key={o} value={o}>{OUTCOME[o].label}</option>)}
          </select>
          {servers.length > 1 && (
            <select aria-label="Server" className={sel} style={{ borderColor: T.border }} value={serverId} onChange={(e) => setServerId(e.target.value)}>
              <option value="">Server: all</option>
              {servers.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          )}
        </div>
      )}>
      {r.isError ? <div className="p-3"><Failed message={errText(r.error, 'view')} onRetry={() => r.refetch()} /></div>
        : !d ? <Loading what="the tool calls" />
          : !d.items.length ? <Empty title="No tool calls in this range." />
            : (
              <div className="overflow-x-auto">
                <table className={`w-full min-w-[980px] table-fixed border-collapse ${DENSE}`}>
                  <colgroup><col style={{ width: 140 }} /><col style={{ width: 90 }} /><col style={{ width: '20%' }} /><col style={{ width: '14%' }} /><col style={{ width: '16%' }} /><col /><col style={{ width: 80 }} /><col style={{ width: 96 }} /></colgroup>
                  <thead><tr><th className={TH}>Time</th><th className={TH}>Outcome</th><th className={TH}>Tool</th><th className={TH}>Server</th><th className={TH}>Key</th><th className={TH}>PC / server</th><th className={`${TH} text-right`}>Took</th><th className={TH}>Guardrails</th></tr></thead>
                  <tbody>
                    {d.items.map((c) => (
                      <CallRow key={c.id} c={c} open={open === c.id} onToggle={() => setOpen(open === c.id ? null : c.id)} />
                    ))}
                  </tbody>
                </table>
              </div>
            )}
      {d && d.total > PAGE_SIZE && (
        <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.ink2 }}>
          <span className="tabular-nums">Page {page} of {pages}</span>
          <button type="button" className={`${btn} inline-flex items-center`} style={{ borderColor: T.border }} disabled={page <= 1} onClick={() => setPaging({ base, page: page - 1 })} aria-label="Previous page"><ChevronLeft size={14} aria-hidden /></button>
          <button type="button" className={`${btn} inline-flex items-center`} style={{ borderColor: T.border }} disabled={page >= pages} onClick={() => setPaging({ base, page: page + 1 })} aria-label="Next page"><ChevronRight size={14} aria-hidden /></button>
        </div>
      )}
    </Box>
  );
}

const decisionOf = (hits: Hit[]) =>
  hits.some((h) => h.action === 'blocked') ? 'blocked' : hits.some((h) => h.action === 'redacted') ? 'redacted'
    : hits.some((h) => h.action === 'warned') ? 'warned' : hits.length ? 'allowed' : null;

function CallRow({ c, open, onToggle }: { c: Call; open: boolean; onToggle: () => void }) {
  const o = OUTCOME[c.outcome] ?? OUTCOME.error;
  return (
    <>
      <tr className="cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F8FAFC]" onClick={onToggle} aria-expanded={open} data-mcp-call={c.outcome}>
        <td className={`${TD} tabular-nums`}>{when(c.created_at)}</td>
        <td className={TD}><span className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: o.c, background: o.bg }}>{o.label}</span></td>
        <td className={`${TD} truncate font-mono`} title={c.reason ?? undefined}>{c.tool ?? '—'}</td>
        <td className={`${TD} truncate`}>{c.server_name ?? '—'}</td>
        <td className={`${TD} truncate`}>{c.key_name ?? '—'}</td>
        <td className={`${TD} truncate`}><Machine machine={c.machine} ip={c.client_ip} host={c.host} /></td>
        <td className={`${TD} text-right tabular-nums`}>{ms(c.latency_ms)}</td>
        <td className={TD}><DecisionChip decision={decisionOf(c.guardrail_hits)} /></td>
      </tr>
      {open && <tr className="border-b border-[#EEF1F4]"><td colSpan={8} className="px-4 py-3" style={{ background: '#FBFCFE' }}><CallDetailView id={c.id} /></td></tr>}
    </>
  );
}

function CallDetailView({ id }: { id: number }) {
  const q = useQuery({ queryKey: [...KEY, 'call', id], queryFn: async () => (await apiClient.get<CallDetail>(`/ai-gateway/mcp-servers/calls/${id}`)).data });
  const d = q.data;
  if (q.isError) return <Failed message={errText(q.error, 'view')} />;
  if (!d) return <Loading what="the tool call" />;
  const pre = 'max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md border bg-white p-2 font-mono text-[11.5px]';
  return (
    <div className="flex flex-col gap-2 text-[12.5px]" style={{ color: T.ink2 }} data-mcp-call-detail>
      {d.reason && <p><b>Why:</b> {d.reason}</p>}
      {d.guardrail_hits.length > 0 && (
        <ul className="list-disc pl-5">
          {d.guardrail_hits.map((h, i) => <li key={i}><b>{h.stage === 'arguments' ? 'Tool input' : 'Tool result'}</b>: {h.guardrail} {h.action} ({h.detail})</li>)}
        </ul>
      )}
      {d.content_status === 'restricted' ? <p style={{ color: T.muted }}>Only administrators read a tool call&apos;s input and result.</p>
        : d.content_status === 'not_captured' ? <p style={{ color: T.muted }}>The input and result were not saved (saving is off for this key or in Settings, or the call was refused first).</p>
          : (
            <div className="grid gap-2 lg:grid-cols-2">
              <div><p className="mb-1 font-semibold">Tool input (masked)</p><pre className={pre} style={{ borderColor: T.border }}>{JSON.stringify(d.arguments, null, 2)}</pre></div>
              <div><p className="mb-1 font-semibold">Tool result (masked)</p><pre className={pre} style={{ borderColor: T.border }}>{JSON.stringify(d.result, null, 2)}</pre></div>
            </div>
          )}
    </div>
  );
}
