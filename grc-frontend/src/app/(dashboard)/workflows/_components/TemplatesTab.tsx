'use client';

// Template library: CAIVA-authored starting points plus the ones users saved from their own
// workflows ("Save as template" in the builder). "Use template" creates the user's own copy,
// switched OFF, and opens it in the builder to pick people and enable it.
import React, { useMemo, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { BookmarkCheck, Clock, Copy, Globe, Hand, LayoutTemplate, Loader2, Search, Trash2, Zap } from 'lucide-react';
import { useToast } from '@/components/ui';
import { workflowsApi, wfError, type Template, type TriggerType } from '@/lib/workflowsApi';
import { ACCENT, ConfirmButton, EmptyBlock, PanelShell, btnRow, inputCls } from '../../reports/shared';
import { FilterChips } from './FilterChips';

const TRIGGER_ICON = { event: Zap, schedule: Clock, webhook: Globe, manual: Hand } as const;
export const TRIGGER_LABEL: Record<TriggerType, string> = {
  event: 'When something happens', schedule: 'On a schedule', webhook: 'Webhook', manual: 'Run by hand',
};
type Source = 'all' | 'builtin' | 'mine';

export default function TemplatesTab() {
  const router = useRouter();
  const qc = useQueryClient();
  const { toast } = useToast();
  const [q, setQ] = useState(useSearchParams().get('q') ?? '');  // ?q= deep link (Help Desk → Workflows)
  const [cat, setCat] = useState('');
  const [trig, setTrig] = useState('');
  const [source, setSource] = useState<Source>('all');
  const [busy, setBusy] = useState<string | null>(null);
  const { data, isLoading } = useQuery({ queryKey: ['wf-templates'], queryFn: workflowsApi.templates, staleTime: 300000 });
  const { data: catalog } = useQuery({ queryKey: ['wf-catalog'], queryFn: workflowsApi.catalog, staleTime: 300000 });

  // each filter's counts reflect the other filters, so a chip never promises results it can't show
  const view = useMemo(() => {
    const all = data ?? [];
    const needle = q.trim().toLowerCase();
    const match = (t: Template, skip?: 'cat' | 'trig' | 'source') =>
      (!needle || `${t.name} ${t.description} ${t.module}`.toLowerCase().includes(needle))
      && (skip === 'cat' || !cat || t.module === cat)
      && (skip === 'trig' || !trig || t.trigger_type === trig)
      && (skip === 'source' || source === 'all' || (source === 'mine') === t.custom);
    const countBy = (skip: 'cat' | 'trig' | 'source', key: (t: Template) => string) => {
      const m: Record<string, number> = {};
      all.filter((t) => match(t, skip)).forEach((t) => { m[key(t)] = (m[key(t)] ?? 0) + 1; });
      return m;
    };
    const g: Record<string, Template[]> = {};
    all.filter((t) => match(t)).forEach((t) => { (g[t.module] ??= []).push(t); });
    // the team's own categories first, then the CAIVA modules alphabetically
    const groups = Object.entries(g).sort(([a, ta], [b, tb]) =>
      Number(tb.some((t) => t.custom)) - Number(ta.some((t) => t.custom)) || a.localeCompare(b));
    return {
      all, groups, shown: groups.reduce((n, [, ts]) => n + ts.length, 0),
      catCounts: countBy('cat', (t) => t.module),
      trigCounts: countBy('trig', (t) => t.trigger_type),
      srcCounts: countBy('source', (t) => (t.custom ? 'mine' : 'builtin')),
    };
  }, [data, q, cat, trig, source]);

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
  const remove = async (t: Template) => {
    setBusy(t.key);
    try {
      await workflowsApi.deleteTemplate(t.id!);
      qc.invalidateQueries({ queryKey: ['wf-templates'] });
    } catch (e) {
      toast({ title: 'Could not delete the template', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };

  const triggerText = (t: Template) => {
    if (t.trigger_type === 'event') return catalog?.triggers.find((x) => x.event === t.trigger_event)?.label ?? t.trigger_event;
    if (t.trigger_type === 'schedule') return `Schedule ${t.schedule_cron} (UTC)`;
    return t.trigger_type === 'webhook' ? 'Incoming webhook' : 'Run by hand';
  };
  const { all, groups, shown, catCounts, trigCounts, srcCounts } = view;
  const filtered = !!(q || cat || trig || source !== 'all');
  const clear = () => { setQ(''); setCat(''); setTrig(''); setSource('all'); };

  return (
    <PanelShell icon={LayoutTemplate} title="Template library"
      description={`${all.length || '…'} ready-made workflows for every CAIVA module, plus the ones your team saved. Using one creates your own copy, switched off, so you can choose the people and turn it on.`}
      actions={
        <div className="relative">
          <Search size={14} className="absolute left-2.5 top-2.5 text-[var(--color-muted)]" />
          <input className={`${inputCls} w-64 pl-8`} placeholder="Search templates" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
      }>
      <div className="mt-4 space-y-2">
        <FilterChips label="Source" value={source === 'all' ? '' : source} onChange={(v) => setSource((v || 'all') as Source)}
          options={[{ value: 'builtin', label: 'CAIVA library', count: srcCounts.builtin ?? 0 },
            { value: 'mine', label: 'Saved by my team', count: srcCounts.mine ?? 0 }]} />
        <FilterChips label="Starts" value={trig} onChange={setTrig}
          options={(Object.keys(TRIGGER_LABEL) as TriggerType[]).map((k) => ({ value: k, label: TRIGGER_LABEL[k], count: trigCounts[k] ?? 0 }))} />
        <FilterChips label="Category" value={cat} onChange={setCat}
          options={Object.keys(catCounts).sort().map((c) => ({ value: c, label: c, count: catCounts[c] ?? 0 }))} />
        {filtered && (
          <div className="text-xs text-[var(--color-muted)]">
            Showing {shown} of {all.length} · <button className="underline" onClick={clear}>Clear filters</button>
          </div>
        )}
      </div>
      {isLoading ? (
        <div className="mt-5 flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading…</div>
      ) : groups.length === 0 ? (
        <EmptyBlock icon={Search} title={source === 'mine' && !q && !cat && !trig ? 'No saved templates yet' : 'No templates match'}>
          {source === 'mine' ? 'Open any workflow and click "Save as template" to keep it here for your team.' : null}
        </EmptyBlock>
      ) : (
        groups.map(([mod, ts]) => (
          <section key={mod} className="mt-6">
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[var(--color-muted)]">{mod} · {ts.length}</h3>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {ts.map((t) => {
                const Icon = TRIGGER_ICON[t.trigger_type] ?? Zap;
                return (
                  <article key={t.key} className="flex flex-col rounded-lg border border-[var(--color-border)] p-3">
                    <div className="flex items-start gap-2">
                      <div className="flex-1 font-medium text-[var(--color-text)]">{t.name}</div>
                      {t.custom && (
                        <span className="inline-flex items-center gap-1 rounded bg-[var(--color-subtle)] px-1.5 py-0.5 text-[10px] text-[var(--color-muted)]">
                          <BookmarkCheck size={11} /> Saved
                        </span>
                      )}
                    </div>
                    <p className="mt-1 flex-1 text-[13px] leading-relaxed text-[var(--color-muted)]">{t.description}</p>
                    <div className="mt-2 flex items-center gap-1.5 text-xs text-[var(--color-muted)]">
                      <Icon size={13} style={{ color: ACCENT }} /> {triggerText(t)} · {t.steps} steps
                    </div>
                    {t.setup.length > 0 && (
                      <ul className="mt-2 list-disc pl-4 text-[11px] text-[var(--color-muted)]">
                        {t.setup.map((s) => <li key={s}>{s}</li>)}
                      </ul>
                    )}
                    <div className="mt-3 flex gap-1">
                      <button className={btnRow} onClick={() => use(t)} disabled={busy !== null}>
                        {busy === t.key ? <Loader2 size={12} className="animate-spin" /> : <Copy size={12} />} Use template
                      </button>
                      {t.custom && t.id != null && (
                        <ConfirmButton label="Delete" confirmLabel="Delete" icon={<Trash2 size={12} />} onConfirm={() => remove(t)} busy={busy === t.key} />
                      )}
                    </div>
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
