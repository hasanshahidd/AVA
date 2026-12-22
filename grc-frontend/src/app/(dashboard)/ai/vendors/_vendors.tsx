'use client';

/** AI Systems > Vendors (plan gap 4): the companies behind the AI the bank uses. The list is filled from local data
 *  (the big AI vendors, AI tools found on PCs that send data out, and the AI gateway's accounts) and kept on the GRC
 *  vendor register (grc_vendors). Per vendor: where it keeps data, whether it trains on our data, contract and DPA,
 *  certifications, risk rating and the next review (overdue flagged). A row opens the vendor panel: details,
 *  the AI vendor questionnaire, what uses the vendor, and past assessments. ?vendor={id} opens one. */
import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, Search } from 'lucide-react';
import { useUrlState } from '@/lib/interactive/nav';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Empty, Failed, Loading, Segmented, TD, TH, dateOnly, errText, input, primary } from '@/components/ai/ui';
import { DENSE } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { VendorPanel, AddVendorPanel } from './_vendor_panel';
import { CONTRACT, QK, TRAINS, getVendors, type Summary, type Vendor } from './_vendors_api';
import { DpaChip, RatingChip, ReviewChip } from './_vendor_chips';

type Filter = 'all' | 'ready' | 'overdue' | 'no_dpa' | 'high' | 'never';
const FILTERS: { value: Filter; label: string }[] = [
  { value: 'all', label: 'All' }, { value: 'ready', label: 'In order' }, { value: 'overdue', label: 'Review overdue' }, { value: 'never', label: 'Never reviewed' },
  { value: 'no_dpa', label: 'No signed DPA' }, { value: 'high', label: 'High risk' },
];
const MATCH: Record<Filter, (v: Vendor) => boolean> = {
  all: () => true, ready: (v) => v.ready, overdue: (v) => v.review.state === 'overdue', never: (v) => v.review.state === 'never',
  no_dpa: (v) => !v.dpa.current, high: (v) => v.risk_rating === 'high' || v.risk_rating === 'critical',
};

function Tiles({ s, setFilter }: { s: Summary; setFilter: (f: Filter) => void }) {
  const tiles: { k: string; n: number; f: Filter; tone?: string; hint: string }[] = [
    { k: 'AI vendors', n: s.total, f: 'all', hint: 'Companies whose AI we use or may use' },
    { k: 'In order: review in date, DPA signed', n: s.ready, f: 'ready', tone: T.success, hint: 'Nothing to chase' },
    { k: 'Review overdue', n: s.review_overdue, f: 'overdue', tone: s.review_overdue ? T.danger : undefined, hint: 'The next review date has passed' },
    { k: 'No signed DPA', n: s.without_dpa, f: 'no_dpa', tone: s.without_dpa ? T.warning : undefined, hint: 'No data processing agreement, or it has expired' },
    { k: 'High or critical risk', n: s.high_risk, f: 'high', tone: s.high_risk ? T.danger : undefined, hint: 'From the questionnaire, or set by hand' },
  ];
  return (
    <div className="grid grid-cols-2 gap-2 md:grid-cols-5" data-ai-vendor-tiles>
      {tiles.map((t) => (
        <button key={t.k} type="button" onClick={() => setFilter(t.f)} title={t.hint}
          className={`flex flex-col items-start rounded-xl border bg-white px-3 py-2 text-left hover:bg-[#F7FAFC] ${focusRing}`} style={{ borderColor: T.border }}>
          <span className="text-[20px] font-bold tabular-nums" style={{ color: t.tone ?? T.text }}>{t.n}</span>
          <span className="text-[11.5px] font-semibold" style={{ color: T.muted }}>{t.k}</span>
        </button>
      ))}
    </div>
  );
}

function UsedBy({ u }: { u: Vendor['used_by'] }) {
  const parts = [
    u.tools ? `${u.tools} tool${u.tools > 1 ? 's' : ''} on ${u.pcs} PC${u.pcs === 1 ? '' : 's'}` : null,
    u.caiva_accounts ? "CAIVA's own model" : null,
    u.own_accounts ? `${u.own_accounts} own account${u.own_accounts > 1 ? 's' : ''}` : null,
  ].filter(Boolean);
  return parts.length ? <span>{parts.join(' · ')}</span> : <span style={{ color: T.faint }}>Not seen in use</span>;
}

function Row({ v, open }: { v: Vendor; open: () => void }) {
  const certs = v.certifications;
  return (
    <tr onClick={open} className="cursor-pointer border-t hover:bg-[#F7FAFC]" style={{ borderColor: T.line }} data-ai-vendor-row={v.name}>
      <td className={TD}>
        <button type="button" onClick={(e) => { e.stopPropagation(); open(); }} className={`text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{v.name}</button>
        {v.website && <div className="truncate text-[11px]" style={{ color: T.muted, maxWidth: 180 }}>{v.website.replace(/^https?:\/\//, '')}</div>}
      </td>
      <td className={TD}>{v.data_location.length ? v.data_location.join(', ') : <span style={{ color: T.faint }}>Not known</span>}</td>
      <td className={TD} style={{ color: v.trains_on_data === 'no' ? T.success : v.trains_on_data === 'unknown' ? T.faint : T.warning }}>{TRAINS[v.trains_on_data]}</td>
      <td className={TD}><DpaChip dpa={v.dpa} /></td>
      <td className={TD}>
        {CONTRACT[v.contract.status]}
        {v.contract.end && <div className="text-[11px]" style={{ color: T.muted }}>to {dateOnly(v.contract.end)}</div>}
      </td>
      <td className={TD}>
        {certs.length ? <span title={certs.join(', ')}>{certs.slice(0, 2).join(', ')}{certs.length > 2 ? ` +${certs.length - 2}` : ''}</span>
          : <span style={{ color: T.faint }}>None recorded</span>}
      </td>
      <td className={TD}><RatingChip r={v.risk_rating} /></td>
      <td className={TD}><ReviewChip review={v.review} /></td>
      <td className={TD}><UsedBy u={v.used_by} /></td>
    </tr>
  );
}

export function VendorsTab() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.list, queryFn: getVendors });
  const [filter, setFilter] = useUrlState<Filter>('vf', 'all', FILTERS.map((f) => f.value), 'replace');
  const [sel, setSel] = useUrlState<string>('vendor', '');
  const [text, setText] = useUrlState<string>('q', '', undefined, 'replace');   // in the URL: AI Systems opens a vendor by name
  const [adding, setAdding] = useState(false);
  const rows = useMemo(() => {
    const t = text.trim().toLowerCase();
    return (q.data?.vendors ?? []).filter((v) => MATCH[filter](v) && (!t || `${v.name} ${v.data_location.join(' ')} ${v.certifications.join(' ')}`.toLowerCase().includes(t)));
  }, [q.data, filter, text]);
  const selId = /^\d+$/.test(sel) ? Number(sel) : null;
  const refresh = () => qc.invalidateQueries({ queryKey: QK.list });

  if (q.isLoading) return <Loading what="AI vendors" />;
  if (q.isError) return <Failed message={errText(q.error, 'see')} onRetry={() => q.refetch()} />;
  const d = q.data!;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-vendors>
      <div className="flex items-start justify-end gap-3">
        <HowThisWorks compact>
          The list fills itself from what CAIVA already knows: the main AI vendors, the vendors of AI tools found on your PCs that send data out,
          and the vendors of the accounts in the AI gateway. Each vendor is kept in the vendor register, so a vendor you already had is reused.
          Answer the AI vendor questionnaire to rate a vendor: it sets the risk rating, records the review, and sets the next review date
          (every 365 days unless you change it). A review is <b>overdue</b> once its date has passed.
        </HowThisWorks>
      </div>
      <Tiles s={d.summary} setFilter={(f) => setFilter(f)} />
      <div className="flex flex-wrap items-center gap-2">
        <Segmented label="Show" value={filter} options={FILTERS} onChange={(f) => setFilter(f)} />
        <label className="relative ml-auto">
          <span className="sr-only">Search vendors</span>
          <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Search name, country, certificate"
            className={`${input} ${focusRing} w-[240px] pl-7`} style={{ borderColor: T.border }} />
        </label>
        {d.can_manage && (
          <button type="button" onClick={() => setAdding(true)} className={primary} style={{ background: T.base }} data-add-ai-vendor>
            <Plus size={14} aria-hidden /> Add AI vendor
          </button>
        )}
      </div>
      <div className="overflow-x-auto rounded-xl border bg-white" style={{ borderColor: T.border }}>
        {rows.length ? (
          <table className={`w-full min-w-[1000px] ${DENSE}`}>
            <thead>
              <tr style={{ background: T.subtle }}>
                {['Vendor', 'Data kept in', 'Trains on our data', 'DPA', 'Contract', 'Certifications', 'Risk', 'Next review', 'Used by'].map((h) => (
                  <th key={h} className={TH} style={{ color: T.muted }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>{rows.map((v) => <Row key={v.id} v={v} open={() => setSel(String(v.id))} />)}</tbody>
          </table>
        ) : (
          <Empty title={filter === 'all' && !text ? 'No AI vendors yet' : 'No vendor matches'}>
            {filter === 'all' && !text ? 'Add one, or wait for AI tools to be found on your PCs.' : 'Try another filter or search.'}
          </Empty>
        )}
      </div>
      <p className="text-[11.5px]" style={{ color: T.faint }}>
        {rows.length} of {d.vendors.length} vendors. &quot;Used by&quot; counts the AI tools found on PCs and the AI gateway accounts of each vendor.
      </p>
      <VendorPanel id={selId} canManage={d.can_manage} providers={d.providers} onClose={() => setSel(null)} onChanged={refresh} />
      <AddVendorPanel open={adding} providers={d.providers} onClose={() => setAdding(false)}
        onAdded={(id) => { setAdding(false); refresh(); setSel(String(id)); }} />
    </div>
  );
}
