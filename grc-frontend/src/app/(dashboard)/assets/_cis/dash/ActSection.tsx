'use client';

/** Act: fix these first (D8), what changed (D10), why checks error (D11), framework impact (D13, locked). */
import { useState } from 'react';
import { ChevronLeft, ChevronRight, Lock } from 'lucide-react';
import { Card, Empty, Loading, Pill, nfmt } from '../../../dashboard/_components/kit';
import { benchShort, sectionLabel, sevTone, Source, useDash, when } from './lib';

type TopRule = { plugin_id: number; rule_id: string; title: string; severity: string; benchmark: string; section: string | null; failing: number; measured: number; new_7d: number };
const PAGE = 8;

export function TopRulesCard({ params, onRule }: { params: Record<string, string>; onRule: (id: number) => void }) {
  const [page, setPage] = useState(0);
  const q = useDash<{ total: number; rules: TopRule[] }>('top-rules', { ...params, limit: PAGE, offset: page * PAGE });
  const rows = q.data?.rules ?? [];
  const max = Math.max(1, ...rows.map((r) => r.measured));
  return (
    <Card title="Fix these first" busy={q.isFetching} sub="Rules failing on the most hosts, weighted by severity. Click a rule to see every asset's result for it.">
      {q.isLoading ? <Loading rows={8} /> : !rows.length ? <Empty title="No failing rule" body="Nothing fails under these filters." /> : <>
        <div role="table" className="mt-2 text-[12px]">
          <div role="row" className="grid grid-cols-[24px_1fr_80px_150px_50px] gap-3 border-b border-[#E2E5EC] pb-1.5 text-[10.5px] font-semibold uppercase tracking-[.06em] text-[#64748B]">
            <span>#</span><span>Rule</span><span>Severity</span><span>Hosts failing</span><span className="text-right" data-tip="Newly failing in the last 7 days">7 d</span>
          </div>
          {rows.map((r, i) => (
            <div key={r.plugin_id} role="row" tabIndex={0} onClick={() => onRule(r.plugin_id)} onKeyDown={(e) => e.key === 'Enter' && onRule(r.plugin_id)}
              className="grid cursor-pointer grid-cols-[24px_1fr_80px_150px_50px] items-center gap-3 border-b border-[#EEF1F5] py-2 hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
              <span className="text-[#94A3B8] tabular-nums">{page * PAGE + i + 1}</span>
              <div className="min-w-0"><p className="m-0 truncate font-semibold text-[#0F172A]" data-tip={r.title}>{r.title}</p>
                <p className="m-0 truncate text-[11px] text-[#64748B]"><code className="text-[10.5px]">{r.rule_id}</code> · {benchShort(r.benchmark)} · {sectionLabel(r.section)}</p></div>
              <Pill tone={sevTone(r.severity)} />
              <span className="flex items-center gap-2" data-tip={`${r.failing} of ${r.measured} measured hosts fail`}>
                <span className="relative block h-[7px] w-[70px] rounded-[4px] bg-[#EEF1F5]"><i className="absolute inset-y-0 left-0 rounded-[4px]" style={{ width: `${(r.failing / max) * 100}%`, background: sevTone(r.severity).c }} /></span>
                <b className="tabular-nums">{nfmt(r.failing)}</b><span className="text-[11px] text-[#94A3B8]">/{nfmt(r.measured)}</span></span>
              <span className={`text-right tabular-nums ${r.new_7d ? 'font-semibold text-[#991B1B]' : 'text-[#94A3B8]'}`}>{r.new_7d ? `+${r.new_7d}` : '0'}</span>
            </div>
          ))}
        </div>
        <div className="mt-2 flex items-center justify-end gap-2 text-[11.5px] text-[#64748B]">
          <span className="tabular-nums">{page * PAGE + 1}–{Math.min(q.data!.total, (page + 1) * PAGE)} of {nfmt(q.data!.total)} failing rules</span>
          <button type="button" aria-label="Previous page" disabled={!page} onClick={() => setPage(page - 1)} className="grid h-7 w-7 cursor-pointer place-items-center rounded-full border border-[#E2E5EC] bg-white disabled:opacity-40"><ChevronLeft size={14} /></button>
          <button type="button" aria-label="Next page" disabled={(page + 1) * PAGE >= q.data!.total} onClick={() => setPage(page + 1)} className="grid h-7 w-7 cursor-pointer place-items-center rounded-full border border-[#E2E5EC] bg-white disabled:opacity-40"><ChevronRight size={14} /></button>
        </div>
      </>}
      <Source>cis-dashboard/top-rules · one GROUP BY plugin over grc_cis_latest_result</Source>
    </Card>
  );
}

export function DriftCard({ params, onRule }: { params: Record<string, string>; onRule: (id: number) => void }) {
  const [days, setDays] = useState(7);
  const q = useDash<any>('drift', { ...params, days });
  const t = q.data?.totals;
  return (
    <Card title={`What changed · last ${days} days`} busy={q.isFetching} sub="Checks whose result flipped between two runs"
      aside={<select aria-label="Days" value={days} onChange={(e) => setDays(Number(e.target.value))} className="h-[28px] rounded-[8px] border border-[#E2E5EC] bg-white px-2 text-[11.5px]">
        {[7, 30, 90].map((d) => <option key={d} value={d}>{d} days</option>)}</select>}>
      {q.isLoading || !t ? <Loading rows={5} /> : <>
        <div className="mt-2 grid grid-cols-2 gap-2.5">
          <div className="rounded-[12px] bg-[#FDECEC] px-3 py-2.5" data-tip="passed → failed"><p className="m-0 text-[11.5px] text-[#991B1B]">Newly failing</p>
            <p className="m-0 text-[22px] font-semibold tabular-nums text-[#991B1B]">{nfmt(t.newly_failing)}</p><p className="m-0 text-[11px] text-[#64748B]">checks · {nfmt(t.newly_failing_hosts)} hosts</p></div>
          <div className="rounded-[12px] bg-[#E7F5EE] px-3 py-2.5" data-tip="failed → passed"><p className="m-0 text-[11.5px] text-[#047857]">Newly passing</p>
            <p className="m-0 text-[22px] font-semibold tabular-nums text-[#047857]">{nfmt(t.newly_fixed)}</p><p className="m-0 text-[11px] text-[#64748B]">checks · {nfmt(t.newly_fixed_hosts)} hosts</p></div>
        </div>
        {t.newly_errored > 0 && <p className="m-0 mt-2 text-[11px] text-[#64748B]">{nfmt(t.newly_errored)} checks went from a verdict to an error (coverage lost)</p>}
        <p className="m-0 mt-3 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Biggest regressions</p>
        {!q.data.regressions.length ? <p className="m-0 mt-1 text-[12px] text-[#94A3B8]">No rule regressed in this period.</p> : (
          <ul className="m-0 mt-1 list-none p-0">
            {q.data.regressions.map((r: any) => (
              <li key={r.plugin_id} tabIndex={0} onClick={() => onRule(r.plugin_id)} onKeyDown={(e) => e.key === 'Enter' && onRule(r.plugin_id)}
                className="grid cursor-pointer grid-cols-[80px_1fr_64px] items-center gap-2 border-b border-[#EEF1F5] py-1.5 text-[12px] last:border-0 hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
                <code className="truncate text-[10.5px] text-[#64748B]">{r.rule_id}</code>
                <span className="truncate" data-tip={r.title}>{r.title} <span className="text-[11px] text-[#94A3B8]">· {when(r.last_at)}</span></span>
                <b className="text-right tabular-nums text-[#991B1B]">{r.hosts} hosts</b>
              </li>
            ))}
          </ul>
        )}
      </>}
      <Source>cis-dashboard/drift?days={days} · status vs prev_status, status_changed_at</Source>
    </Card>
  );
}

export function ErrorsCard({ params }: { params: Record<string, string> }) {
  const q = useDash<{ total: number; causes: { code: string; label: string; fix: string; checks: number; hosts: number }[] }>('errors', params);
  const max = Math.max(1, ...(q.data?.causes ?? []).map((c) => c.checks));
  return (
    <Card title="Why checks error" busy={q.isFetching} sub={q.data ? `${nfmt(q.data.total)} checks returned no verdict, grouped by cause, each with its fix` : 'Checks that returned no verdict'}>
      {q.isLoading ? <Loading rows={5} /> : !q.data?.causes.length ? <Empty compact title="No errored checks" body="Every applicable check returned a verdict." /> : (
        <ul className="m-0 mt-2 flex list-none flex-col gap-2.5 p-0">
          {q.data.causes.map((c) => (
            <li key={c.code} data-tip={`${c.checks.toLocaleString()} checks on ${c.hosts} hosts · code ${c.code}`} tabIndex={0}>
              <div className="flex items-baseline justify-between gap-2"><span className="text-[12.5px] font-semibold">{c.label}</span><b className="tabular-nums">{nfmt(c.checks)}</b></div>
              <p className="m-0 text-[11px] text-[#64748B]">Fix: {c.fix} · {c.hosts} hosts</p>
              <span className="mt-1 block h-[6px] rounded-[3px] bg-[#EEF1F5]"><i className="block h-full rounded-[3px] bg-[#64748B]" style={{ width: `${(c.checks / max) * 100}%` }} /></span>
            </li>
          ))}
        </ul>
      )}
      <Source>cis-dashboard/errors · latest results grouped by error_code (normalised from error_message)</Source>
    </Card>
  );
}

export function FrameworkCard() {
  return (
    <Card title="Framework impact" sub="Which ISO 27001 / NIST CSF / PCI DSS controls each failing rule affects"
      aside={<span className="inline-flex items-center gap-1 rounded-full bg-[#F1F5F9] px-2 py-[2px] text-[11px] font-semibold text-[#475569]"><Lock size={11} /> Not available yet</span>}>
      <p className="m-0 mt-2 text-[12px] leading-[1.55] text-[#64748B]">
        Rule-to-framework links are not in the data yet: the rule → framework control table is empty, and CIS Controls v8 ids are stored on only a handful of rules.
        Unlock: fix the PDF parser’s CIS Controls extraction, re-parse the benchmarks, then load the CIS Controls v8 → ISO / NIST / PCI crosswalks (PLAN.md §7).
      </p>
    </Card>
  );
}
