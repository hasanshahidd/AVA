'use client';

/** Administration > Advisory automation: on/off, how often each feed is fetched, how often
 *  advisories are re-checked against the estate. The Advisories page shows the live status. */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { RefreshCw } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { advisoriesApi } from '@/lib/api';
import { ago, until, type AutomationStatus } from '../../advisories/_components/automation';

type Form = { enabled: boolean; recheck: number; sources: Record<string, { enabled: boolean; minutes: number | null }> };

const KIND: Record<string, string> = { api: 'API', rss: 'Advisory feed', news: 'Security news', pdf: 'PDF (needs review)' };

function toForm(d: AutomationStatus): Form {
  return {
    enabled: d.enabled, recheck: d.recheck_minutes,
    sources: Object.fromEntries([...d.sources, ...(d.pdf_sources ?? [])].map((s) => [s.key, { enabled: s.enabled, minutes: s.minutes === s.default_minutes ? null : s.minutes }])),
  };
}

const errText = (e: unknown) => {
  const r = (e as { response?: { status?: number; data?: { detail?: string } } })?.response;
  return r?.status === 403 ? 'You need Administration rights to change these settings.' : r?.data?.detail ?? 'Could not save.';
};

export default function AdvisoryAutomationPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['advisory-automation'], queryFn: async () => (await advisoriesApi.automation()).data as AutomationStatus });
  const [form, setForm] = useState<Form | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => { if (q.data && !form) setForm(toForm(q.data)); }, [q.data, form]);
  const d = q.data;
  const dirty = useMemo(() => !!d && !!form && JSON.stringify(form) !== JSON.stringify(toForm(d)), [d, form]);

  if (q.isError) return <p className="p-4 text-[13px]" style={{ color: T.danger }}>Could not load the advisory automation settings.</p>;
  if (!d || !form) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Loading advisory automation settings…</p>;

  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      const res = await advisoriesApi.saveAutomation({
        enabled: form.enabled, recheck_minutes: form.recheck,
        sources: Object.fromEntries(Object.entries(form.sources).map(([k, v]) => [k, { enabled: v.enabled, minutes: v.minutes ?? 0 }])),
      });
      qc.setQueryData(['advisory-automation'], res.data);
      setForm(toForm(res.data as AutomationStatus));
      setMsg({ ok: true, text: 'Saved.' });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(false); }
  };
  const setSrc = (key: string, patch: Partial<Form['sources'][string]>) =>
    setForm({ ...form, sources: { ...form.sources, [key]: { ...form.sources[key], ...patch } } });
  const input = 'w-20 rounded-md border px-2 py-1 text-[12.5px]';

  return (
    <div className="flex min-h-0 flex-col" data-adv-automation-admin>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <RefreshCw size={20} style={{ color: T.base }} aria-hidden /> Advisory automation
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
            CAIVA fetches security advisories from the feeds below on their own schedule and checks each one against your assets.
            New advisories are matched as soon as they arrive. <Link href="/advisories" className="font-semibold underline" style={{ color: T.base }}>See the live status on Advisories</Link>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {msg && <span role="status" data-save-msg={msg.ok ? 'ok' : 'error'} className="text-[12px] font-semibold" style={{ color: msg.ok ? T.success : T.danger }}>{msg.text}</span>}
          <button type="button" disabled={!dirty || busy} onClick={() => { setForm(toForm(d)); setMsg(null); }} data-action="cancel"
            className="rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:opacity-50" style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
          <button type="button" disabled={!dirty || busy} onClick={save} data-action="save"
            className="rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:opacity-50" style={{ background: T.base }}>
            {busy ? 'Saving…' : 'Save'}
          </button>
        </div>
      </div>
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl border bg-white px-4 py-3 text-[12.5px]" style={{ borderColor: T.border, color: T.ink2 }}>
            <label className="flex items-center gap-2 font-semibold" style={{ color: T.text }}>
              <input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} data-field="enabled" />
              Fetch and re-check advisories automatically
            </label>
            <label className="flex items-center gap-2">
              Re-check every advisory against the assets every
              <input type="number" min={d.min_minutes} className={input} style={{ borderColor: T.border }} value={form.recheck} data-field="recheck"
                onChange={(e) => setForm({ ...form, recheck: Number(e.target.value) })} /> minutes
            </label>
            <span className="text-[11.5px]" style={{ color: T.faint }}>
              Also re-checked right away when new advisories arrive, and within 5 minutes of new scan findings or asset changes.
              Last re-check {ago(d.recheck.last?.started_at)}; next {until(d.recheck.next_at)}.
            </span>
          </div>
          <div className="overflow-hidden rounded-xl border bg-white" style={{ borderColor: T.border }}>
            <table className="w-full text-[12.5px]">
              <thead>
                <tr className="text-left text-[11px] uppercase tracking-wide">
                  {['Feed', 'Type', 'Region', 'Automatic', 'Every (minutes)', 'Last fetch', 'Next fetch'].map((h) => (
                    <th key={h} className="px-3 py-2 font-bold !bg-primary-700 !text-white">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {[...d.sources, ...(d.pdf_sources ?? [])].map((s) => {
                  const f = form.sources[s.key];
                  const lr = s.last_run;
                  return (
                    <tr key={s.key} className="border-t" style={{ borderColor: T.border }} data-source={s.key}>
                      <td className="px-3 py-1.5 font-semibold" style={{ color: T.text }}>{s.name}</td>
                      <td className="px-3 py-1.5" style={{ color: T.muted }}>{KIND[s.kind] ?? s.kind}</td>
                      <td className="px-3 py-1.5" style={{ color: T.muted }}>{s.region}</td>
                      <td className="px-3 py-1.5">
                        <input type="checkbox" checked={f.enabled} onChange={(e) => setSrc(s.key, { enabled: e.target.checked })} aria-label={`Fetch ${s.name} automatically`} />
                      </td>
                      <td className="px-3 py-1.5">
                        <input type="number" min={d.min_minutes} className={input} style={{ borderColor: T.border }} placeholder={String(s.default_minutes)}
                          value={f.minutes ?? ''} disabled={!f.enabled} aria-label={`Minutes between fetches of ${s.name}`}
                          onChange={(e) => setSrc(s.key, { minutes: e.target.value === '' ? null : Number(e.target.value) })} />
                        {f.minutes == null && <span className="ml-1.5 text-[11px]" style={{ color: T.faint }}>default</span>}
                      </td>
                      <td className="px-3 py-1.5" style={{ color: lr?.ok === false ? T.danger : T.muted }} title={lr?.error ?? ''}>
                        {!lr ? 'Not yet' : lr.ok === false ? `Failed ${ago(lr.started_at)}` : `${ago(lr.started_at)}${lr.created ? `, ${lr.created} new` : ''}`}
                      </td>
                      <td className="px-3 py-1.5" style={{ color: T.muted }}>{s.enabled && d.enabled ? until(s.next_at) : 'Off'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="text-[11.5px]" style={{ color: T.faint }}>
            Feeds need no keys. Security news sites are read from their public RSS only; an item becomes an advisory when it names a CVE.
            PDF sources are scraped on their schedule (at most 3 new PDFs a run); uploaded or scraped PDF advisories still wait
            for a person to confirm their CVEs, then they are matched at once.
          </p>
        </div>
      </OneWindow>
    </div>
  );
}
