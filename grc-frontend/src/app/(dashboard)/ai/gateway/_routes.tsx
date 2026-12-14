'use client';

/** Routes tab: the model name an app sends ("route") mapped to one of the tenant's AI provider accounts and a
 *  model. Administrators add, change, turn off, delete and test a route (the test is the AI provider accounts
 *  test: one small real call). */
import { useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, Route as RouteIcon } from 'lucide-react';
import apiClient from '@/lib/api';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, errText, getRoutes, type Connection, type Route, type RouteBody, type TestResult } from './_api';
import { Empty, Failed, Loading, TD, TH, btn, compact, input, label, ms, primary } from '@/components/ai/ui';
import { Cost } from './_parts';
import { BrandLogo } from '@/components/ui/BrandLogo';

function RouteForm({ route, connections, onDone }: { route: Route | null; connections: Connection[]; onDone: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState<RouteBody>(route
    ? { name: route.name, connection_id: route.connection_id, model: route.model, description: route.description,
        max_output_tokens: route.max_output_tokens, enabled: route.enabled }
    : { name: '', connection_id: connections[0]?.id ?? 0, model: connections[0]?.models[0] ?? '', description: null,
        max_output_tokens: null, enabled: true });
  const conn = connections.find((c) => c.id === f.connection_id);
  const save = useMutation({
    mutationFn: async () => {
      const body = { ...f, name: f.name.trim(), model: f.model.trim(), description: f.description?.trim() || null };
      return route ? (await apiClient.put(`/ai-gateway/routes/${route.id}`, body)).data : (await apiClient.post('/ai-gateway/routes', body)).data;
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['ai-gateway'] }); onDone(); },
  });
  const field = `${input} ${focusRing}`;
  const bad = !f.name.trim() || !f.model.trim() || !f.connection_id
    || (f.max_output_tokens != null && (!Number.isInteger(f.max_output_tokens) || f.max_output_tokens <= 0));
  return (
    <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!bad) save.mutate(); }}>
      {save.isError && <Failed message={errText(save.error)} />}
      <label className={label}>Route name <span className="font-normal" style={{ color: T.muted }}>(what apps send as &quot;model&quot;)</span>
        <input className={`${field} font-mono`} style={{ borderColor: T.border }} value={f.name} maxLength={100} required autoFocus placeholder="e.g. chat-default"
          onChange={(e) => setF({ ...f, name: e.target.value })} />
        {route && f.name.trim() !== route.name && <span className="font-normal" style={{ color: T.warning }}>Apps that send &quot;{route.name}&quot; stop working until they use the new name. Keys limited to this route keep it.</span>}
      </label>
      <label className={label}>Model connection
        <select className={field} style={{ borderColor: T.border }} value={f.connection_id}
          onChange={(e) => { const c = connections.find((x) => x.id === Number(e.target.value)); setF({ ...f, connection_id: Number(e.target.value), model: c?.models[0] ?? f.model }); }}>
          {connections.map((c) => <option key={c.id} value={c.id}>{c.name} · {c.provider_label}</option>)}
        </select>
      </label>
      <label className={label}>Model
        <input className={`${field} font-mono`} style={{ borderColor: T.border }} value={f.model} maxLength={200} required list="gateway-models"
          onChange={(e) => setF({ ...f, model: e.target.value })} />
        <datalist id="gateway-models">{conn?.models.map((m) => <option key={m} value={m} />)}</datalist>
      </label>
      <label className={label}>Description <span className="font-normal" style={{ color: T.muted }}>(optional)</span>
        <input className={field} style={{ borderColor: T.border }} value={f.description ?? ''} maxLength={300} onChange={(e) => setF({ ...f, description: e.target.value })} />
      </label>
      <label className={label}>Most output tokens per call <span className="font-normal" style={{ color: T.muted }}>(optional; lowers an app&apos;s max_tokens)</span>
        <input type="number" min={1} className={field} style={{ borderColor: T.border }} value={f.max_output_tokens ?? ''}
          onChange={(e) => setF({ ...f, max_output_tokens: e.target.value.trim() === '' ? null : Number(e.target.value) })} />
      </label>
      <label className="flex items-center gap-2 text-[12.5px]">
        <input type="checkbox" className={focusRing} checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} />
        In use (a turned-off route answers &quot;model not found&quot;)
      </label>
      <div className="flex justify-end">
        <button type="submit" className={primary} style={{ background: T.base }} disabled={bad || save.isPending}>{route ? 'Save changes' : 'Add route'}</button>
      </div>
    </form>
  );
}

export function RoutesTab() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.routes, queryFn: getRoutes });
  const [panel, setPanel] = useState<{ route: Route | null } | null>(null);
  const [tests, setTests] = useState<Record<number, TestResult | 'running'>>({});
  const remove = useMutation({
    mutationFn: async (r: Route) => (await apiClient.delete(`/ai-gateway/routes/${r.id}`)).data,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-gateway'] }),
  });
  const runTest = async (r: Route) => {
    setTests((t) => ({ ...t, [r.id]: 'running' }));
    try {
      const res = (await apiClient.post<TestResult>(`/ai-gateway/routes/${r.id}/test`)).data;
      setTests((t) => ({ ...t, [r.id]: res }));
    } catch (e) {
      setTests((t) => ({ ...t, [r.id]: { ok: false, message: errText(e, 'test'), model: null, latency_ms: null } }));
    }
  };
  const askDelete = async (r: Route) => {
    if (await confirmDialog({ title: 'Delete route', danger: true, confirmLabel: 'Delete route',
      message: `Delete the route "${r.name}"? Apps that send "${r.name}" get "model not found". Past requests stay in the log.` })) remove.mutate(r);
  };
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d) return <Loading what="the routes" />;
  const canEdit = d.can_edit;
  const noConn = !d.connections.length;
  const add = canEdit && !noConn
    ? <button type="button" className={primary} style={{ background: T.base }} onClick={() => setPanel({ route: null })}><Plus size={14} aria-hidden /> New route</button>
    : undefined;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-routes>
      {remove.isError && <Failed message={errText(remove.error, 'delete')} />}
      <Box title="Routes" sub="Apps choose a route by sending its name as the model. The provider key stays in CAIVA." right={add}>
        {!d.routes.length ? (
          <Empty title="No routes yet." action={noConn
            ? <Link href="/ai/gateway?tab=providers" className={`text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Add an AI model connection first</Link>
            : add}>
            {noConn ? 'A route sends calls to one of your AI provider accounts (OpenAI, Azure OpenAI, Anthropic or a self-hosted model).'
              : 'Add a route such as "chat-default" and point it at a model connection.'}
          </Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className={`w-full min-w-[900px] table-fixed border-collapse ${DENSE}`}>
              <colgroup>
                <col style={{ width: '18%' }} /><col style={{ width: '22%' }} /><col style={{ width: '18%' }} /><col style={{ width: 80 }} />
                <col style={{ width: 150 }} />{canEdit && <><col /><col style={{ width: 186 }} /></>}
              </colgroup>
              <thead>
                <tr>
                  <th className={TH}>Route</th><th className={TH}>Connection</th><th className={TH}>Model</th><th className={TH}>State</th>
                  <th className={TH}>Last 7 days</th>{canEdit && <><th className={TH}>Test</th><th className={TH}><span className="sr-only">Actions</span></th></>}
                </tr>
              </thead>
              <tbody>
                {d.routes.map((r) => {
                  const t = tests[r.id];
                  return (
                    <tr key={r.id} className="border-b border-[#EEF1F4] last:border-0" data-route-row={r.name}>
                      <td className={TD}>
                        <span className="block truncate font-mono font-semibold" style={{ color: T.text }} title={r.name}>{r.name}</span>
                        {r.description && <span className="block truncate text-[11px]" style={{ color: T.muted }} title={r.description}>{r.description}</span>}
                      </td>
                      <td className={`${TD} truncate`}>{r.connection ? <>{r.connection.name} <span style={{ color: T.muted }}>· {r.connection.provider_label}</span></> : <span style={{ color: T.danger }}>Connection removed</span>}</td>
                      <td className={`${TD} truncate font-mono text-[11.5px]`} title={r.model}><BrandLogo kind="model" id={r.model} name={r.model} size={14} decorative className="mr-1.5 align-[-3px]" />{r.model}</td>
                      <td className={TD}>
                        <span className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold" style={r.enabled ? { color: T.success, background: '#ECFDF5' } : { color: T.ink2, background: T.track }}>
                          {r.enabled ? 'In use' : 'Off'}
                        </span>
                      </td>
                      <td className={`${TD} tabular-nums`}>{compact(r.last_7d.requests)} calls · <Cost cost={r.price_basis ? r.last_7d.cost_usd : null} basis={r.price_basis} tokens={r.price_basis ? null : r.last_7d.requests} canSet={canEdit} />
                        {r.last_7d.errors > 0 && <span className="block text-[11px]" style={{ color: T.danger }}>{compact(r.last_7d.errors)} error{r.last_7d.errors === 1 ? '' : 's'}</span>}
                      </td>
                      {canEdit && <td className={TD} aria-live="polite">
                        {t === 'running' ? <span style={{ color: T.muted }}>Testing…</span>
                          : t ? <span className="block truncate" style={{ color: t.ok ? T.success : T.danger }} title={t.message}>{t.ok ? `Answered in ${ms(t.latency_ms)}` : t.message}</span>
                            : <span style={{ color: T.muted }}>Not tested this visit</span>}
                      </td>}
                      {canEdit && (
                        <td className={`${TD} text-right`}>
                          <span className="inline-flex gap-1.5">
                            <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2 }} disabled={t === 'running' || !r.connection} onClick={() => runTest(r)}
                              title="One small real call through this route's connection" aria-label={`Test ${r.name}`}>Test</button>
                            <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2 }} onClick={() => setPanel({ route: r })} aria-label={`Edit ${r.name}`}>Edit</button>
                            <button type="button" className={btn} style={{ borderColor: '#FECACA', color: T.danger }} disabled={remove.isPending} onClick={() => askDelete(r)} aria-label={`Delete ${r.name}`}>Delete</button>
                          </span>
                        </td>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Box>
      <RightSlidePanel isOpen={panel != null} onClose={() => setPanel(null)} width="w-full max-w-lg"
        title={<span className="inline-flex items-center gap-2"><RouteIcon size={16} aria-hidden />{panel?.route ? `Edit ${panel.route.name}` : 'New route'}</span>}>
        {panel && <RouteForm key={panel.route?.id ?? 'new'} route={panel.route} connections={d.connections} onDone={() => setPanel(null)} />}
      </RightSlidePanel>
    </div>
  );
}
