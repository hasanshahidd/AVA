'use client';

/** Rule drawer: one CIS rule across the filtered estate — tiles, failing by criticality, 90-day line, every asset's result. */
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useRouter } from 'next/navigation';
import { Download, X } from 'lucide-react';
import { compliancePluginsApi } from '@/lib/api';
import { Empty, Loading, Pill, nfmt } from '../../../dashboard/_components/kit';
import { benchShort, cap, critTone, CRIT_ORDER, METHOD, sectionLabel, sevTone, STATUS, useDash, when } from './lib';
import { Spark } from './viz';
import { openAsset } from './AssetsSection';

const PAGE = 25;
const FOCUS = 'outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]';

export function RuleDrawer({ pluginId, params, onClose }: { pluginId: number; params: Record<string, string>; onClose: () => void }) {
  const router = useRouter();
  const [page, setPage] = useState(0);
  const [shown, setShown] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const info = useDash<any>(`rule/${pluginId}`, params);
  const list = useDash<{ total: number; assets: any[] }>(`rule/${pluginId}/assets`, { ...params, skip: page * PAGE, limit: PAGE });
  const r = info.data?.rule, t = info.data?.tiles;

  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    const id = requestAnimationFrame(() => setShown(true));
    panel.current?.focus();
    return () => { cancelAnimationFrame(id); prev?.focus?.(); };
  }, []);
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') { e.stopPropagation(); onClose(); return; }
    if (e.key !== 'Tab' || !panel.current) return;
    const els = Array.from(panel.current.querySelectorAll<HTMLElement>('button,a,[tabindex="0"]')).filter((x) => !x.hasAttribute('disabled'));
    if (!els.length) return;
    if (e.shiftKey && document.activeElement === els[0]) { e.preventDefault(); els[els.length - 1].focus(); }
    else if (!e.shiftKey && document.activeElement === els[els.length - 1]) { e.preventDefault(); els[0].focus(); }
  };
  const exportCsv = async () => {
    const res = await compliancePluginsApi.cisDash(`rule/${pluginId}/assets`, { ...params, format: 'csv' });
    const url = URL.createObjectURL(new Blob([res.data], { type: 'text/csv' }));
    const a = Object.assign(document.createElement('a'), { href: url, download: `cis-rule-${r?.rule_id ?? pluginId}-assets.csv` });
    a.click(); URL.revokeObjectURL(url);
  };
  const hist = (info.data?.history ?? []) as { day: string; failing: number | null; measured: number | null }[];

  return createPortal(
    <div className="fixed inset-0 z-[1000]" onKeyDown={onKey}>
      <div className={`absolute inset-0 bg-[rgba(15,23,42,.28)] transition-opacity duration-300 motion-reduce:transition-none ${shown ? 'opacity-100' : 'opacity-0'}`} onClick={onClose} aria-hidden />
      <div ref={panel} tabIndex={-1} role="dialog" aria-modal="true" aria-label={r ? `Rule ${r.rule_id}` : 'Rule'}
        className={`absolute inset-y-0 right-0 flex w-[620px] max-w-full flex-col bg-white shadow-[-12px_0_32px_-12px_rgba(15,23,42,.35)] outline-none transition-transform duration-[320ms] ease-out motion-reduce:transition-none ${shown ? 'translate-x-0' : 'translate-x-full'}`}
        style={{ fontFamily: "var(--font-poppins), 'Poppins', system-ui, sans-serif" }}>
        <div className="flex items-start gap-3 border-b border-[#E2E5EC] px-5 py-4">
          <div className="min-w-0 flex-1">
            {r ? <>
              <p className="m-0 flex flex-wrap items-center gap-2 text-[11px] text-[#64748B]"><code>{r.rule_id}</code> · {benchShort(r.benchmark)} · {sectionLabel(r.section)}{r.level && <> · {r.level}</>}</p>
              <h2 className="m-0 mt-1 !text-[15px] font-bold leading-snug text-[#0F172A]">{r.title}</h2>
              <div className="mt-1.5 flex gap-2"><Pill tone={sevTone(r.severity)} />{r.runner_type === 'manual' && <Pill tone={METHOD.manual}>Attestation rule</Pill>}</div>
            </> : <Loading rows={2} />}
          </div>
          <button type="button" onClick={onClose} aria-label="Close rule" className={`grid h-8 w-8 shrink-0 place-items-center rounded-full border-0 bg-transparent text-[#64748B] hover:bg-[#F6F7FB] ${FOCUS}`}><X size={16} /></button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4">
          {t && <div className="grid grid-cols-4 gap-2">
            {[['Failing', t.failed, STATUS.failed], ['Passing', t.passed, STATUS.passed], ['Errors', t.error, STATUS.error], ['New 7 d', t.new_7d, STATUS.failed]].map(([l, n, tone]: any) => (
              <div key={l} className="rounded-[10px] px-3 py-2" style={{ background: tone.bg }}><p className="m-0 text-[11px]" style={{ color: tone.ink }}>{l}</p><p className="m-0 text-[18px] font-semibold tabular-nums text-[#0F172A]">{nfmt(n)}</p></div>
            ))}
          </div>}
          {info.data && <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-[1fr_190px]">
            <div>
              <p className="m-0 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Hosts failing · last 90 days</p>
              <Spark values={hist.map((h) => h.failing)} w={330} h={56} color="#B91C1C" dirColor={false} tip={`${hist[0]?.day}: ${hist[0]?.failing ?? '—'} failing → today: ${hist[hist.length - 1]?.failing ?? '—'}`} />
            </div>
            <div>
              <p className="m-0 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Failing by criticality</p>
              {[...(info.data.by_criticality as any[])].sort((a, b) => CRIT_ORDER.indexOf(a.criticality) - CRIT_ORDER.indexOf(b.criticality)).map((c) => (
                <div key={c.criticality} className="mt-1 flex items-center gap-2 text-[11.5px]"><span className="w-[70px]"><Pill tone={critTone(c.criticality)} /></span>
                  <b className="tabular-nums">{c.failing}</b><span className="text-[#94A3B8]">/ {c.measured}</span></div>
              ))}
            </div>
          </div>}
          {r?.remediation && <details className="mt-4 rounded-[10px] border border-[#EEF1F5] px-3 py-2" open>
            <summary className="cursor-pointer text-[12px] font-semibold">Remediation</summary>
            <p className="m-0 mt-1 whitespace-pre-line text-[12px] leading-[1.55] text-[#334155]">{r.remediation}</p></details>}
          {r?.rationale && <details className="mt-2 rounded-[10px] border border-[#EEF1F5] px-3 py-2">
            <summary className="cursor-pointer text-[12px] font-semibold">Why it matters</summary>
            <p className="m-0 mt-1 whitespace-pre-line text-[12px] leading-[1.55] text-[#334155]">{r.rationale}</p></details>}
          <div className="mt-4 flex items-center justify-between">
            <p className="m-0 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Every asset · failing first, then most critical</p>
            <button type="button" onClick={exportCsv} className={`inline-flex cursor-pointer items-center gap-1 rounded-[8px] border border-[#E2E5EC] bg-white px-2 py-1 text-[11.5px] font-semibold ${FOCUS}`}><Download size={12} /> CSV</button>
          </div>
          {list.isLoading ? <Loading rows={6} /> : !list.data?.assets.length ? <Empty compact title="No asset result for this rule" /> : <>
            <ul className="m-0 mt-1 list-none p-0">
              {list.data.assets.map((a) => (
                <li key={a.asset_id} tabIndex={0} onClick={() => openAsset(router, a.asset_id)} onKeyDown={(e) => e.key === 'Enter' && openAsset(router, a.asset_id)}
                  className={`grid cursor-pointer grid-cols-[1fr_92px_110px] items-start gap-2 border-b border-[#EEF1F5] py-2 text-[12px] hover:bg-[#F6F7FB] ${FOCUS}`}>
                  <div className="min-w-0"><p className="m-0 truncate font-semibold">{a.name}</p>
                    <p className="m-0 truncate text-[11px] text-[#64748B]">{a.os_normalized || '—'} · {a.criticality === 'unset' ? 'Not set' : cap(a.criticality)}{a.found ? <> · <span data-tip={a.found}>{a.found}</span></> : null}</p></div>
                  <Pill tone={STATUS[a.status] ?? STATUS.pending} />
                  <p className="m-0 text-right text-[11px] text-[#64748B]">{when(a.started_at)} · {METHOD[a.method]?.label ?? a.method}
                    {a.prev_status && a.prev_status !== a.status && <><br /><span className="text-[10.5px]">was {STATUS[a.prev_status]?.label ?? a.prev_status} until {when(a.status_changed_at)}</span></>}</p>
                </li>
              ))}
            </ul>
            <div className="mt-2 flex items-center justify-end gap-2 text-[11.5px] text-[#64748B]">
              <span className="tabular-nums">{page * PAGE + 1}–{Math.min(list.data.total, (page + 1) * PAGE)} of {nfmt(list.data.total)}</span>
              <button type="button" disabled={!page} onClick={() => setPage(page - 1)} className={`rounded-[8px] border border-[#E2E5EC] bg-white px-2 py-1 disabled:opacity-40 ${FOCUS}`}>Previous</button>
              <button type="button" disabled={(page + 1) * PAGE >= list.data.total} onClick={() => setPage(page + 1)} className={`rounded-[8px] border border-[#E2E5EC] bg-white px-2 py-1 disabled:opacity-40 ${FOCUS}`}>Next</button>
            </div>
          </>}
        </div>
      </div>
    </div>,
    document.body,
  );
}
