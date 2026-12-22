'use client';

/*
 * API categories in the catalogue: the filter / group-by bar with the bank API map, the category chips on a row,
 * and the classification section of an API (why, per-operation categories, manual override).
 * Data: GET /api-security/map, GET /api-security/categories, GET|PUT /api-security/apis/{id}/classification.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import apiClient from '@/lib/api';
import { ApiCategory, Categories, MAP_KEY, SELECT, errText, labelOf, useCategories, useCategorised } from './apiCategories';

type Ctl = ReturnType<typeof useCategorised>;

/** Filters (domain, channel, exposure, sensitivity) and group-by; the bank API map above the list sets the same filters. */
export function ApiCategoryBar({ ctl, shown, total }: { ctl: Ctl; shown: number; total: number }) {
  const c = ctl.cats.data;
  const f = ctl.filters;
  const any = f.domain || f.channel || f.exposure || f.sens;
  const sel = (label: string, value: string, set: (v: string | null) => void, list: { key: string; label: string }[] | undefined, extra?: { key: string; label: string }) => (
    <select aria-label={label} className={SELECT} value={value} onChange={(e) => set(e.target.value || null)}>
      <option value="">{label}: all</option>
      {(list ?? []).concat(extra ? [extra] : []).map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
    </select>
  );
  return (
    <div className="flex flex-col gap-2 border-t border-[#EEF1F4] px-4 py-2" data-api-category-bar>
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-[#334155]">
        {sel('Domain', f.domain, ctl.set.domain, c?.domains)}
        {sel('Channel', f.channel, ctl.set.channel, c?.channels, { key: 'unknown', label: 'Not known' })}
        {sel('Exposure', f.exposure, ctl.set.exposure, c?.exposures)}
        {sel('Data', f.sens, ctl.set.sens, c?.sensitivity, { key: 'none', label: 'No sensitive data' })}
        <span className="ml-2">Group by</span>
        <select aria-label="Group APIs by" className={SELECT} value={f.group} onChange={(e) => ctl.set.group((e.target.value || null) as any)}>
          <option value="">none</option><option value="domain">domain</option><option value="channel">channel</option><option value="exposure">exposure</option>
        </select>
        {any && <button type="button" className="text-[11.5px] font-semibold text-[#005B96] hover:underline"
          onClick={() => { ctl.set.domain(null); ctl.set.channel(null); ctl.set.exposure(null); ctl.set.sens(null); }}>Clear filters</button>}
        <span className="ml-auto text-[11.5px] text-[#64748B]">{any ? `${shown} of ${total} APIs` : ''}</span>
      </div>
    </div>
  );
}

const EXPOSURE_TONE: Record<string, string> = { internet: 'text-[#B23A3A]', partner: 'text-[#B45309]', internal: 'text-[#1e7a42]', unknown: 'text-[#64748B]' };

/** One line under the API name: domain · channels · exposure · sensitive data · found by. */
export function CategoryChips({ c, cats }: { c: ApiCategory | undefined; cats: Categories | undefined }) {
  if (!c) return null;
  const sens = c.sensitivity.filter((s) => s !== 'none');
  return (
    <span className="mt-0.5 block text-[11px] text-[#475569]" data-api-category={c.id}>
      <b className="font-semibold">{labelOf(cats?.domains, c.domain)}</b>
      {c.channels.length > 0 && <> · {c.channels.map((k) => labelOf(cats?.channels, k)).join(', ')}</>}
      {' · '}<span className={EXPOSURE_TONE[c.exposure] ?? ''}>{labelOf(cats?.exposures, c.exposure)}</span>
      {sens.length > 0 && <> · {sens.map((k) => labelOf(cats?.sensitivity, k)).join(', ')}</>}
      {c.manual_fields.length > 0 && <span title={`set by ${c.manual_by ?? 'a person'}`}> · set by hand</span>}
      {c.found_by.length > 0 && <span className="block text-[#64748B]">found by: {c.found_by.join(', ')}</span>}
    </span>
  );
}

type Classified = ApiCategory & { operations_classified: { method: string; path: string; domain: string; sensitivity: string[] }[] };

/** Detail panel section: categories, why, operations by domain, and the manual override (audited). */
export function ApiClassification({ id, canEdit }: { id: number; canEdit: boolean }) {
  const qc = useQueryClient();
  const cats = useCategories();
  const d = useQuery({ queryKey: ['api-catalogue', id, 'classification'], queryFn: async () => (await apiClient.get(`/api-security/apis/${id}/classification`)).data as Classified });
  const [msg, setMsg] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: async (body: Record<string, unknown>) => (await apiClient.put(`/api-security/apis/${id}/classification`, body)).data as Classified,
    onSuccess: (x) => { qc.setQueryData(['api-catalogue', id, 'classification'], x); qc.invalidateQueries({ queryKey: MAP_KEY }); setMsg('Saved. Kept on every later sync.'); },
    onError: (e) => setMsg(errText(e)),
  });
  const a = d.data;
  const c = cats.data;
  if (d.isLoading || !a || !c) return <div className="flex items-center gap-2 text-[12px] text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" />Reading categories…</div>;
  const manual = new Set(a.manual_fields);
  const tag = (k: string) => (manual.has(k) ? <span className="ml-1 text-[10.5px] font-semibold text-[#B45309]">by hand</span> : <span className="ml-1 text-[10.5px] text-[#64748B]">auto</span>);
  const reset = (k: string) => manual.has(k) && canEdit
    ? <button type="button" className="ml-2 text-[11px] text-[#005B96] hover:underline" disabled={save.isPending} onClick={() => save.mutate({ [k]: null })}>back to automatic</button> : null;
  const byDomain = a.operations_classified.reduce<Record<string, number>>((m, o) => ({ ...m, [o.domain]: (m[o.domain] ?? 0) + 1 }), {});
  return (
    <section className="flex flex-col gap-2.5 rounded-[10px] border border-[#E2E5EC] p-3" data-api-classification>
      <h3 className="m-0 text-[12.5px]">Category <span className="font-normal text-[#64748B]">(confidence {Math.round((a.confidence ?? 0) * 100)}%)</span></h3>
      {msg && <p className="m-0 rounded-[8px] bg-[#F1F5F9] px-3 py-1.5 text-[12px] text-[#334155]">{msg}</p>}
      <div className="grid grid-cols-[110px_1fr] items-center gap-x-3 gap-y-2 text-[12.5px]">
        <label className="text-[#64748B]" htmlFor="api-cl-domain">Domain</label>
        <span>{canEdit ? <select id="api-cl-domain" className={SELECT} value={a.domain} disabled={save.isPending} onChange={(e) => save.mutate({ domain: e.target.value })}>
          {c.domains.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}</select> : labelOf(c.domains, a.domain)}{tag('domain')}{reset('domain')}</span>
        <span className="text-[#64748B]">Channels</span>
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1">{c.channels.map((o) => (
          <label key={o.key} className="flex items-center gap-1 text-[12px]"><input type="checkbox" disabled={!canEdit || save.isPending} checked={a.channels.includes(o.key)}
            onChange={(e) => save.mutate({ channels: e.target.checked ? [...a.channels, o.key] : a.channels.filter((x) => x !== o.key) })} />{o.label}</label>))}
          {tag('channels')}{reset('channels')}</span>
        <label className="text-[#64748B]" htmlFor="api-cl-exposure">Exposure</label>
        <span>{canEdit ? <select id="api-cl-exposure" className={SELECT} value={a.exposure} disabled={save.isPending} onChange={(e) => save.mutate({ exposure: e.target.value })}>
          {c.exposures.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}</select> : labelOf(c.exposures, a.exposure)}{tag('exposure')}{reset('exposure')}</span>
        <span className="text-[#64748B]">Sensitive data</span>
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1">{c.sensitivity.map((o) => (
          <label key={o.key} className="flex items-center gap-1 text-[12px]"><input type="checkbox" disabled={!canEdit || save.isPending} checked={a.sensitivity.includes(o.key)}
            onChange={(e) => { const next = (e.target.checked ? [...a.sensitivity, o.key] : a.sensitivity.filter((x) => x !== o.key)).filter((x) => x !== 'none'); save.mutate({ sensitivity: next.length ? next : ['none'] }); }} />{o.label}</label>))}
          {tag('sensitivity')}{reset('sensitivity')}</span>
        <span className="text-[#64748B]">Found by</span><span>{a.found_by?.join(', ') || '—'}</span>
      </div>
      {a.manual_fields.length > 0 && <p className="m-0 text-[11px] text-[#64748B]">Set by hand by {a.manual_by ?? 'a person'}{a.manual_at ? ` on ${a.manual_at.slice(0, 10)}` : ''}; an automatic sync never changes it.</p>}
      <details className="text-[11.5px] text-[#475569]"><summary className="cursor-pointer font-semibold text-[#334155]">Why (rules that matched)</summary>
        <ul className="m-0 mt-1 list-disc pl-5">{(a.why ?? []).map((w, i) => <li key={i}>{w}</li>)}</ul></details>
      {a.operations_classified.length > 0 && (
        <details className="text-[11.5px] text-[#475569]"><summary className="cursor-pointer font-semibold text-[#334155]">
          Operations by domain: {Object.entries(byDomain).map(([k, n]) => `${labelOf(c.domains, k)} ${n}`).join(', ')}</summary>
          <div className="mt-1 max-h-[220px] overflow-auto rounded-[8px] border border-[#E2E5EC]"><table className="w-full border-collapse"><tbody>
            {a.operations_classified.map((o, i) => (
              <tr key={`${o.method}-${o.path}-${i}`} className="border-b border-[#EEF1F4]">
                <td className="w-16 px-2 py-0.5 font-mono text-[10.5px] font-semibold">{o.method}</td>
                <td className="px-2 py-0.5 font-mono text-[11px]" style={{ overflowWrap: 'anywhere' }}>{o.path}</td>
                <td className="px-2 py-0.5">{labelOf(c.domains, o.domain)}</td>
                <td className="px-2 py-0.5">{o.sensitivity.filter((s) => s !== 'none').map((s) => labelOf(c.sensitivity, s)).join(', ')}</td>
              </tr>))}
          </tbody></table></div></details>
      )}
    </section>
  );
}
