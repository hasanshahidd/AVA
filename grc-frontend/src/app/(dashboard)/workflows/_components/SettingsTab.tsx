'use client';

// Workflow settings (administrators change them, everyone with Workflows access can read them):
//   Allowed hosts  the only hosts a "Call an HTTP API" step may reach
//   Secrets        API keys steps use as {{secret.name}}; values are write-only, never shown again
//   Connections    the Slack / Teams / ServiceNow / Jira connections steps can use (by ID)
import React, { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Globe, KeyRound, Loader2, Lock, Plug, Plus, Settings2, Trash2 } from 'lucide-react';
import { useToast } from '@/components/ui';
import { workflowsApi, wfError, type WfSettings } from '@/lib/workflowsApi';
import { ACCENT, ConfirmButton, EmptyBlock, PanelShell, btnPrimary, inputCls } from '../../reports/shared';

const NAME = /^[a-z][a-z0-9_]{0,63}$/;

function Card({ icon: Icon, title, hint, children }: { icon: typeof Globe; title: string; hint: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-xl border border-[var(--color-border)] p-4">
      <div className="mb-1 flex items-center gap-2">
        <Icon size={16} style={{ color: ACCENT }} />
        <h3 className="text-sm font-semibold text-[var(--color-text)]">{title}</h3>
      </div>
      <p className="mb-3 text-xs text-[var(--color-muted)]">{hint}</p>
      {children}
    </section>
  );
}

export default function SettingsTab() {
  const qc = useQueryClient();
  const { toast } = useToast();
  const { data, isLoading } = useQuery({ queryKey: ['wf-settings'], queryFn: workflowsApi.settings });
  const [hosts, setHosts] = useState('');
  const [name, setName] = useState('');
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  useEffect(() => { if (data) setHosts(data.http_allowed_hosts.join('\n')); }, [data]);

  const call = async (key: string, fn: () => Promise<WfSettings>, ok: string) => {
    setBusy(key);
    try {
      qc.setQueryData(['wf-settings'], await fn());
      toast({ title: ok, type: 'success' });
      return true;
    } catch (e) {
      toast({ title: 'Could not save', message: wfError(e), type: 'error' });
      return false;
    } finally {
      setBusy(null);
    }
  };

  if (isLoading || !data) {
    return <PanelShell icon={Settings2} title="Settings"><div className="mt-4 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={15} className="animate-spin" /> Loading…</div></PanelShell>;
  }
  const ro = !data.can_manage;
  const hostList = hosts.split(/[\s,]+/).map((h) => h.trim()).filter(Boolean);
  const hostsDirty = hostList.join('\n') !== data.http_allowed_hosts.join('\n');
  const nameOk = NAME.test(name);

  return (
    <PanelShell icon={Settings2} title="Settings" description="What workflows may reach outside CAIVA. Only administrators can change these.">
      {ro && (
        <div className="mt-4 flex items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-subtle)] px-3 py-2 text-xs text-[var(--color-muted)]">
          <Lock size={13} /> You can view these settings. Ask an administrator to change them.
        </div>
      )}
      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card icon={Globe} title="Allowed hosts" hint={<>
          A <b>Call an HTTP API</b> step can only reach these hosts, over HTTPS. One per line, e.g. <code>api.example.com</code>,
          or <code>*.example.com</code> for its subdomains. Internal and cloud-metadata addresses are always blocked.</>}>
          <textarea className={`${inputCls} h-40 font-mono text-xs`} value={hosts} onChange={(e) => setHosts(e.target.value)} disabled={ro}
            placeholder={'api.example.com\n*.hooks.example.org'} aria-label="Allowed hosts" spellCheck={false} />
          {!ro && (
            <div className="mt-2 flex items-center gap-2">
              <span className="text-xs text-[var(--color-muted)]">{hostList.length} {hostList.length === 1 ? 'host' : 'hosts'}</span>
              <button className={`${btnPrimary} ml-auto`} style={{ background: ACCENT }} disabled={!hostsDirty || busy !== null}
                onClick={() => call('hosts', () => workflowsApi.setAllowedHosts(hostList), 'Allowed hosts saved')}>
                {busy === 'hosts' ? <Loader2 size={14} className="animate-spin" /> : null} Save hosts
              </button>
            </div>
          )}
        </Card>

        <Card icon={KeyRound} title="Secrets" hint={<>
          API keys and tokens, stored encrypted. Use them in a step as <code>{'{{secret.name}}'}</code>. A value is never shown
          again and never appears in run history, exports or the activity log.</>}>
          {data.secrets.length === 0 ? (
            <p className="text-sm text-[var(--color-muted)]">No secrets yet.</p>
          ) : (
            <ul className="divide-y divide-[var(--color-border)] rounded-lg border border-[var(--color-border)]">
              {data.secrets.map((s) => (
                <li key={s} className="flex items-center gap-2 px-3 py-2 text-sm">
                  <code className="text-[var(--color-text)]">{`{{secret.${s}}}`}</code>
                  <span className="text-xs text-[var(--color-muted)]">••••••</span>
                  {!ro && (
                    <span className="ml-auto">
                      <ConfirmButton label="Delete" confirmLabel="Delete secret" icon={<Trash2 size={13} />} busy={busy === s}
                        onConfirm={() => call(s, () => workflowsApi.deleteSecret(s), `Secret ${s} deleted`)} />
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
          {!ro && (
            <form className="mt-3 grid gap-2 sm:grid-cols-[1fr_1.4fr_auto]" autoComplete="off"
              onSubmit={async (e) => { e.preventDefault(); if (await call('new', () => workflowsApi.setSecret(name, value), `Secret ${name} saved`)) { setName(''); setValue(''); } }}>
              <input className={inputCls} placeholder="name, e.g. api_token" value={name} aria-label="Secret name"
                onChange={(e) => setName(e.target.value.toLowerCase())} aria-invalid={!!name && !nameOk} />
              <input className={inputCls} type="password" placeholder="value" value={value} aria-label="Secret value"
                onChange={(e) => setValue(e.target.value)} autoComplete="new-password" />
              <button className={btnPrimary} style={{ background: ACCENT }} disabled={!nameOk || !value || busy !== null} type="submit">
                {busy === 'new' ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
                {data.secrets.includes(name) ? 'Replace' : 'Add'}
              </button>
              {name && !nameOk && <p className="text-xs text-[var(--color-danger)] sm:col-span-3">Lowercase letters, digits and _, starting with a letter.</p>}
            </form>
          )}
        </Card>
      </div>

      <div className="mt-4">
        <Card icon={Plug} title="Chat and ticketing connections" hint={<>
          Steps like <b>Post to Slack</b> or <b>Create ticket in ServiceNow / Jira</b> use one of these by its ID.
          Add connections under Administration → Integrations.</>}>
          {data.connections.length === 0 ? (
            <EmptyBlock icon={Plug} title="No chat or ticketing connections yet" />
          ) : (
            <table className="w-full text-sm">
              <thead><tr className="text-left text-xs text-[var(--color-muted)]"><th className="py-1">ID</th><th className="py-1">Name</th><th className="py-1">Tool</th><th className="py-1">Use for</th></tr></thead>
              <tbody>{data.connections.map((c) => (
                <tr key={c.id} className="border-t border-[var(--color-border)]">
                  <td className="py-1.5 tabular-nums">{c.id}</td><td className="py-1.5">{c.name}</td>
                  <td className="py-1.5 text-[var(--color-muted)]">{c.provider_label}</td>
                  <td className="py-1.5 text-[var(--color-muted)]">{c.category === 'collab' ? 'Chat messages' : 'External tickets'}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </Card>
      </div>
    </PanelShell>
  );
}
