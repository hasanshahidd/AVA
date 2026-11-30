'use client';

// Template library: CAIVA-authored starting points. "Use template" creates the user's
// own copy, switched OFF, and opens it in the builder to pick people and enable it.
import React, { useMemo, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { Clock, Copy, Globe, Hand, LayoutTemplate, Loader2, Search, Zap } from 'lucide-react';
import { useToast } from '@/components/ui';
import { workflowsApi, wfError, type Template } from '@/lib/workflowsApi';
import { ACCENT, EmptyBlock, PanelShell, btnRow, inputCls } from '../../reports/shared';

const TRIGGER_ICON = { event: Zap, schedule: Clock, webhook: Globe, manual: Hand } as const;

export default function TemplatesTab() {
  const router = useRouter();
  const { toast } = useToast();
  const [q, setQ] = useState(useSearchParams().get('q') ?? '');  // ?q= deep link (Help Desk → Workflows)
  const [busy, setBusy] = useState<string | null>(null);
  const { data, isLoading } = useQuery({ queryKey: ['wf-templates'], queryFn: workflowsApi.templates, staleTime: 300000 });
  const { data: catalog } = useQuery({ queryKey: ['wf-catalog'], queryFn: workflowsApi.catalog, staleTime: 300000 });

  const groups = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const g: Record<string, Template[]> = {};
    (data ?? [])
      .filter((t) => !needle || `${t.name} ${t.description} ${t.module}`.toLowerCase().includes(needle))
      .forEach((t) => { (g[t.module] ??= []).push(t); });
    return Object.entries(g);
  }, [data, q]);

  const use = async (t: Template) => {
    setBusy(t.key);
    try {
      const wf = await workflowsApi.useTemplate(t.key);
      router.push(`/workflows/${wf.id}`);
    } catch (e) {
      toast({ title: 'Could not create from template', message: wfError(e), type: 'error' });
      setBusy(null);
    }
  };

  const triggerText = (t: Template) => {
    if (t.trigger_type === 'event') return catalog?.triggers.find((x) => x.event === t.trigger_event)?.label ?? t.trigger_event;
    if (t.trigger_type === 'schedule') return `Schedule ${t.schedule_cron} (UTC)`;
    return t.trigger_type === 'webhook' ? 'Incoming webhook' : 'Run by hand';
  };

  return (
    <PanelShell icon={LayoutTemplate} title="Template library"
      description={`${data?.length ?? '…'} ready-made workflows for every CAIVA module. Using one creates your own copy, switched off, so you can choose the people and turn it on.`}
      actions={
        <div className="relative">
          <Search size={14} className="absolute left-2.5 top-2.5 text-[var(--color-muted)]" />
          <input className={`${inputCls} w-64 pl-8`} placeholder="Search templates" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      }>
      {isLoading ? (
        <div className="mt-5 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading…</div>
      ) : groups.length === 0 ? (
        <EmptyBlock icon={Search} title="No templates match" />
      ) : (
        groups.map(([mod, ts]) => (
          <section key={mod} className="mt-6">
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[var(--color-muted)]">{mod} · {ts.length}</h3>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {ts.map((t) => {
                const Icon = TRIGGER_ICON[t.trigger_type] ?? Zap;
                return (
                  <article key={t.key} className="flex flex-col rounded-lg border border-[var(--color-border)] p-3">
                    <div className="font-medium text-[var(--color-text)]">{t.name}</div>
                    <p className="mt-1 flex-1 text-[13px] leading-relaxed text-[var(--color-muted)]">{t.description}</p>
                    <div className="mt-2 flex items-center gap-1.5 text-xs text-[var(--color-muted)]">
                      <Icon size={13} style={{ color: ACCENT }} /> {triggerText(t)} · {t.steps} steps
                    </div>
                    {t.setup.length > 0 && (
                      <ul className="mt-2 list-disc pl-4 text-[11px] text-[var(--color-muted)]">
                        {t.setup.map((s) => <li key={s}>{s}</li>)}
                      </ul>
                    )}
                    <button className={`${btnRow} mt-3 self-start`} onClick={() => use(t)} disabled={busy !== null}>
                      {busy === t.key ? <Loader2 size={12} className="animate-spin" /> : <Copy size={12} />} Use template
                    </button>
                  </article>
                );
              })}
            </div>
          </section>
        ))
      )}
    </PanelShell>
  );
}
