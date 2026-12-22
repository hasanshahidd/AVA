'use client';

/** The AI vendor panel (Vendors tab): Details (view or edit), Questionnaire, Used by, History; and the Add panel.
 *  Saves go to /ai/vendors (PATCH: every field of the form; null clears). Private file. */
import { useEffect, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Failed, Field, Loading, Segmented, btn, dateOnly, errText, input, label, primary } from '@/components/ai/ui';
import { confirmDialog } from '../../helpdesk/_confirm';
import { systemHref } from '../systems/_api';
import { Questionnaire } from './_vendor_questionnaire';
import { DpaChip, RatingChip, ReviewChip } from './_vendor_chips';
import {
  COMMON_CERTS, CONTRACT, DPA, QK, RATING, TRAINS, addVendor, getVendor, removeVendor, saveVendor,
  type ContractStatus, type DpaStatus, type Rating, type Trains, type VendorDetail,
} from './_vendors_api';

type Section = 'details' | 'questionnaire' | 'used' | 'history';
const SECTIONS: { value: Section; label: string }[] = [
  { value: 'details', label: 'Details' }, { value: 'questionnaire', label: 'Questionnaire' },
  { value: 'used', label: 'Used by' }, { value: 'history', label: 'History' },
];
const box = `${input} ${focusRing}`;
const list = (s: string) => s.split(',').map((x) => x.trim()).filter(Boolean);

type Form = {
  name: string; website: string; provider: string; data_location: string; trains_on_data: Trains;
  contract_status: ContractStatus; contract_start: string; contract_end: string;
  dpa_status: DpaStatus; dpa_signed_on: string; dpa_expires_on: string; certifications: string;
  risk_rating: Rating | ''; next_review: string; review_every_days: string; notes: string;
};
const toForm = (v: VendorDetail): Form => ({
  name: v.name, website: v.website ?? '', provider: v.provider ?? '', data_location: v.data_location.join(', '),
  trains_on_data: v.trains_on_data, contract_status: v.contract.status, contract_start: v.contract.start ?? '',
  contract_end: v.contract.end ?? '', dpa_status: v.dpa.status, dpa_signed_on: v.dpa.signed_on ?? '',
  dpa_expires_on: v.dpa.expires_on ?? '', certifications: v.certifications.join(', '), risk_rating: v.risk_rating ?? '',
  next_review: v.review.next ?? '', review_every_days: String(v.review.every_days), notes: v.notes ?? '',
});
const toBody = (f: Form) => ({
  name: f.name.trim(), website: f.website.trim() || null, provider: f.provider || null, data_location: list(f.data_location),
  trains_on_data: f.trains_on_data, contract_status: f.contract_status, contract_start: f.contract_start || null,
  contract_end: f.contract_end || null, dpa_status: f.dpa_status, dpa_signed_on: f.dpa_signed_on || null,
  dpa_expires_on: f.dpa_expires_on || null, certifications: list(f.certifications), risk_rating: f.risk_rating || null,
  next_review: f.next_review || null, review_every_days: Number(f.review_every_days) || null, notes: f.notes.trim() || null,
});

function Select<V extends string>({ k, value, options, onChange, disabled }: {
  k: string; value: V; options: Record<V, string>; onChange: (v: V) => void; disabled: boolean;
}) {
  return (
    <label className={label} style={{ color: T.ink2 }}>{k}
      <select value={value} disabled={disabled} onChange={(e) => onChange(e.target.value as V)} className={box} style={{ borderColor: T.border }}>
        {(Object.keys(options) as V[]).map((o) => <option key={o} value={o}>{options[o]}</option>)}
      </select>
    </label>
  );
}

function Text({ k, value, onChange, disabled, type = 'text', placeholder, hint }: {
  k: string; value: string; onChange: (v: string) => void; disabled: boolean; type?: string; placeholder?: string; hint?: string;
}) {
  return (
    <label className={label} style={{ color: T.ink2 }}>{k}
      <input type={type} value={value} disabled={disabled} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} className={box} style={{ borderColor: T.border }} />
      {hint && <span className="text-[11px] font-normal" style={{ color: T.muted }}>{hint}</span>}
    </label>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <fieldset className="grid grid-cols-1 gap-3 rounded-lg border p-3 sm:grid-cols-2" style={{ borderColor: T.border }}>
      <legend className="px-1 text-[11.5px] font-bold uppercase tracking-[.04em]" style={{ color: T.muted }}>{title}</legend>
      {children}
    </fieldset>
  );
}

function Details({ v, canManage, providers, onSaved, onRemoved }: {
  v: VendorDetail; canManage: boolean; providers: string[]; onSaved: (d: VendorDetail) => void; onRemoved: () => void;
}) {
  const [f, setF] = useState<Form>(() => toForm(v));
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  useEffect(() => { setF(toForm(v)); }, [v]);
  const set = <K extends keyof Form>(k: K) => (x: Form[K]) => { setSaved(false); setF((o) => ({ ...o, [k]: x })); };
  const ro = !canManage || busy;
  const save = async () => {
    setBusy(true); setErr(null);
    try { onSaved(await saveVendor(v.id, toBody(f))); setSaved(true); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const remove = async () => {
    if (!(await confirmDialog({ message: `Remove ${v.name} from AI vendors? Its record and assessments stay in the vendor register.`, danger: true, confirmLabel: 'Remove' }))) return;
    try { await removeVendor(v.id); onRemoved(); } catch (e) { setErr(errText(e, 'remove')); }
  };
  const addCert = (c: string) => { const cur = list(f.certifications); if (!cur.includes(c)) set('certifications')([...cur, c].join(', ')); };
  return (
    <div className="flex flex-col gap-3" data-ai-vendor-details>
      <Group title="Vendor">
        <Text k="Name" value={f.name} onChange={set('name')} disabled={ro} />
        <Text k="Website" value={f.website} onChange={set('website')} disabled={ro} placeholder="https://" />
        <label className={`${label} sm:col-span-2`} style={{ color: T.ink2 }}>Matches AI tools and accounts of
          <select value={f.provider} disabled={ro} onChange={(e) => set('provider')(e.target.value)} className={box} style={{ borderColor: T.border }}>
            <option value="">None (no link)</option>
            {providers.map((p) => <option key={p} value={p}>{p}</option>)}
          </select>
          <span className="text-[11px] font-normal" style={{ color: T.muted }}>Used to show which AI tools on PCs and which AI gateway accounts belong to this vendor.</span>
        </label>
      </Group>
      <Group title="Your data">
        <Text k="Data kept in" value={f.data_location} onChange={set('data_location')} disabled={ro} placeholder="e.g. United States, EU" hint="Countries or regions, separated by commas." />
        <Select k="Trains its models on our data" value={f.trains_on_data} options={TRAINS} onChange={set('trains_on_data')} disabled={ro} />
      </Group>
      <Group title="Contract and data processing agreement (DPA)">
        <Select k="Contract" value={f.contract_status} options={CONTRACT} onChange={set('contract_status')} disabled={ro} />
        <Select k="DPA" value={f.dpa_status} options={DPA} onChange={set('dpa_status')} disabled={ro} />
        <Text k="Contract starts" type="date" value={f.contract_start} onChange={set('contract_start')} disabled={ro} />
        <Text k="DPA signed on" type="date" value={f.dpa_signed_on} onChange={set('dpa_signed_on')} disabled={ro} />
        <Text k="Contract ends" type="date" value={f.contract_end} onChange={set('contract_end')} disabled={ro} />
        <Text k="DPA expires on" type="date" value={f.dpa_expires_on} onChange={set('dpa_expires_on')} disabled={ro} hint="Leave empty if it does not expire." />
      </Group>
      <Group title="Assurance and review">
        <div className="sm:col-span-2">
          <Text k="Certifications" value={f.certifications} onChange={set('certifications')} disabled={ro} placeholder="e.g. ISO/IEC 27001, SOC 2 Type II" hint="Separated by commas." />
          {!ro && (
            <div className="mt-1.5 flex flex-wrap gap-1">
              {COMMON_CERTS.filter((c) => !list(f.certifications).includes(c)).map((c) => (
                <button key={c} type="button" onClick={() => addCert(c)} className={`rounded-full border px-2 py-0.5 text-[11px] ${focusRing}`} style={{ borderColor: T.border, color: T.base }}>+ {c}</button>
              ))}
            </div>
          )}
        </div>
        <Select k="Risk rating" value={f.risk_rating} options={{ '': 'Not rated', ...RATING } as Record<Rating | '', string>} onChange={set('risk_rating')} disabled={ro} />
        <Text k="Next review" type="date" value={f.next_review} onChange={set('next_review')} disabled={ro} hint="Set by the questionnaire; you can change it." />
        <Text k="Review every (days)" type="number" value={f.review_every_days} onChange={set('review_every_days')} disabled={ro} hint="30 to 1095 days." />
        <div className="flex flex-col gap-1 text-[12px]" style={{ color: T.ink2 }}>
          <span className="font-semibold">Last reviewed</span><span>{dateOnly(v.review.last)}</span>
        </div>
      </Group>
      <label className={label} style={{ color: T.ink2 }}>Notes
        <textarea rows={3} value={f.notes} disabled={ro} onChange={(e) => set('notes')(e.target.value)} className={box} style={{ borderColor: T.border }} />
      </label>
      {err && <p role="alert" className="text-[12.5px]" style={{ color: T.danger }}>{err}</p>}
      {canManage && (
        <div className="flex items-center justify-between gap-2">
          <button type="button" onClick={remove} className={btn} style={{ borderColor: '#FECACA', color: T.danger }}>Remove vendor</button>
          <span className="flex items-center gap-2">
            {saved && <span role="status" className="text-[12px]" style={{ color: T.success }}>Saved</span>}
            <button type="button" onClick={save} disabled={busy || !f.name.trim()} className={primary} style={{ background: T.base }} data-save-ai-vendor>Save</button>
          </span>
        </div>
      )}
    </div>
  );
}

function LinkList({ title, empty, children, more }: { title: string; empty: string; children: ReactNode[]; more?: ReactNode }) {
  return (
    <section className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between"><h3 className="text-[12.5px] font-bold" style={{ color: T.text }}>{title}</h3>{more}</div>
      {children.length ? <ul className="m-0 flex list-none flex-col gap-1 p-0">{children}</ul> : <p className="text-[12px]" style={{ color: T.muted }}>{empty}</p>}
    </section>
  );
}
const li = 'flex items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-[12px]';

function UsedBy({ v }: { v: VendorDetail }) {
  const acc = (a: VendorDetail['accounts']['own'][number]) => (
    <li key={a.id} className={li} style={{ borderColor: T.border }}>
      <span className="font-semibold" style={{ color: T.text }}>{a.name}</span>
      <span className="truncate" style={{ color: T.muted }}>{a.service}{a.models.length ? ` · ${a.models.slice(0, 3).join(', ')}` : ''}</span>
    </li>
  );
  const gw = (tab: string) => <Link href={`/ai/gateway?tab=${tab}`} className={`text-[11.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Open AI gateway</Link>;
  return (
    <div className="flex flex-col gap-4" data-ai-vendor-used-by>
      {!v.provider && <p className="rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: T.border, background: T.subtle, color: T.ink2 }}>
        This vendor is not matched to any AI tools or accounts. Pick one under Details › &quot;Matches AI tools and accounts of&quot;.</p>}
      <LinkList title="AI tools found on PCs" empty="None of this vendor's AI tools has been found on a PC.">
        {v.tools.map((t) => (
          <li key={t.key} className={li} style={{ borderColor: T.border }}>
            <Link href={`/assets?tab=ai&q=${encodeURIComponent(t.name)}`} className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{t.name}</Link>
            <span style={{ color: T.muted }}>{t.category} · {t.pcs} PC{t.pcs === 1 ? '' : 's'}</span>
          </li>
        ))}
      </LinkList>
      <LinkList title="CAIVA's own model" empty="CAIVA's own model does not run on this vendor." more={v.accounts.caiva.length ? gw('keys') : undefined}>
        {v.accounts.caiva.map(acc)}
      </LinkList>
      <LinkList title="Your own AI accounts" empty="No AI account of yours with this vendor is in the AI gateway." more={v.accounts.own.length ? gw('providers') : undefined}>
        {v.accounts.own.map(acc)}
      </LinkList>
      <LinkList title="Help Desk contracts" empty="No Help Desk contract names this vendor as the supplier."
        more={v.contracts.length ? <Link href="/helpdesk/contracts" className={`text-[11.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Open contracts</Link> : undefined}>
        {v.contracts.map((c) => (
          <li key={c.id} className={li} style={{ borderColor: T.border }}>
            <span><span className="font-mono" style={{ color: T.muted }}>{c.reference}</span> <span className="font-semibold" style={{ color: T.text }}>{c.title}</span></span>
            <span className="capitalize" style={{ color: T.muted }}>{c.status}</span>
          </li>
        ))}
      </LinkList>
      <LinkList title="AI systems" empty={v.systems_available ? 'No AI system in AI Systems names this vendor.' : 'The AI systems register could not be read just now.'}
        more={v.systems?.length ? <Link href="/ai/systems" className={`text-[11.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Open AI systems</Link> : undefined}>
        {(v.systems ?? []).map((s) => (
          <li key={s.id} className={li} style={{ borderColor: T.border }}>
            <Link href={systemHref(s.name)} className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{s.name}</Link>
            <span className="capitalize" style={{ color: T.muted }}>{s.stage}</span>
          </li>
        ))}
      </LinkList>
    </div>
  );
}

function History({ v }: { v: VendorDetail }) {
  if (!v.assessments.length) return <p className="text-[12.5px]" style={{ color: T.muted }}>No questionnaire has been answered for this vendor yet.</p>;
  return (
    <table className="w-full text-[12px]" data-ai-vendor-history>
      <thead><tr style={{ color: T.muted }}>{['Version', 'Answered', 'Risk', 'Score', 'Weak points'].map((h) => <th key={h} className="px-2 py-1.5 text-left text-[10.5px] uppercase">{h}</th>)}</tr></thead>
      <tbody>
        {v.assessments.map((a) => (
          <tr key={a.id} className="border-t" style={{ borderColor: T.line }}>
            <td className="px-2 py-1.5">v{a.version}</td><td className="px-2 py-1.5">{dateOnly(a.completed_at)}</td>
            <td className="px-2 py-1.5"><RatingChip r={a.rating} /></td>
            <td className="px-2 py-1.5 tabular-nums">{a.score == null ? '—' : `${a.score}/100`}</td>
            <td className="px-2 py-1.5 tabular-nums">{a.findings}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function VendorPanel({ id, canManage, providers, onClose, onChanged }: {
  id: number | null; canManage: boolean; providers: string[]; onClose: () => void; onChanged: () => void;
}) {
  const qc = useQueryClient();
  const [section, setSection] = useState<Section>('details');
  useEffect(() => { setSection('details'); }, [id]);
  const q = useQuery({ queryKey: QK.one(id ?? 0), queryFn: () => getVendor(id!), enabled: id != null });
  const put = (d: VendorDetail) => { qc.setQueryData(QK.one(d.id), d); onChanged(); };
  const v = q.data;
  return (
    <RightSlidePanel isOpen={id != null} onClose={onClose} width="w-full max-w-2xl" title={v?.name ?? 'AI vendor'}
      subtitle={v ? `Data kept in: ${v.data_location.join(', ') || 'not known'} · Trains on our data: ${TRAINS[v.trains_on_data]}` : undefined}>
      {q.isLoading && <Loading what="the vendor" />}
      {q.isError && <Failed message={errText(q.error, 'see')} onRetry={() => q.refetch()} />}
      {v && (
        <div className="flex flex-col gap-3" data-ai-vendor-panel={v.name}>
          <dl className="grid grid-cols-[auto_1fr_auto_1fr] items-center gap-x-3 gap-y-1.5 rounded-lg border p-3" style={{ borderColor: T.border, background: T.subtle }}>
            <Field k="Risk"><RatingChip r={v.risk_rating} /></Field>
            <Field k="Next review"><ReviewChip review={v.review} /></Field>
            <Field k="DPA"><DpaChip dpa={v.dpa} /></Field>
            <Field k="Contract">{CONTRACT[v.contract.status]}{v.contract.end ? ` to ${dateOnly(v.contract.end)}` : ''}</Field>
          </dl>
          <Segmented label="Vendor sections" value={section} options={SECTIONS} onChange={setSection} />
          {section === 'details' && <Details v={v} canManage={canManage} providers={providers} onSaved={put} onRemoved={() => { onChanged(); onClose(); }} />}
          {section === 'questionnaire' && <Questionnaire v={v} canManage={canManage} onSaved={put} />}
          {section === 'used' && <UsedBy v={v} />}
          {section === 'history' && <History v={v} />}
        </div>
      )}
    </RightSlidePanel>
  );
}

export function AddVendorPanel({ open, providers, onClose, onAdded }: {
  open: boolean; providers: string[]; onClose: () => void; onAdded: (id: number) => void;
}) {
  const [name, setName] = useState('');
  const [website, setWebsite] = useState('');
  const [provider, setProvider] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (open) { setName(''); setWebsite(''); setProvider(''); setErr(null); } }, [open]);
  const add = async () => {
    setBusy(true); setErr(null);
    try { onAdded((await addVendor({ name: name.trim(), website: website.trim() || null, provider: provider || null })).id); }
    catch (e) { setErr(errText(e, 'add')); } finally { setBusy(false); }
  };
  return (
    <RightSlidePanel isOpen={open} onClose={onClose} title="Add AI vendor" subtitle="A company whose AI you use that CAIVA has not found by itself.">
      <div className="flex flex-col gap-3">
        <Text k="Name" value={name} onChange={setName} disabled={busy} />
        <Text k="Website" value={website} onChange={setWebsite} disabled={busy} placeholder="https://" />
        <label className={label} style={{ color: T.ink2 }}>Matches AI tools and accounts of
          <select value={provider} disabled={busy} onChange={(e) => setProvider(e.target.value)} className={box} style={{ borderColor: T.border }}>
            <option value="">None (no link)</option>
            {providers.map((p) => <option key={p} value={p}>{p}</option>)}
          </select>
        </label>
        {err && <p role="alert" className="text-[12.5px]" style={{ color: T.danger }}>{err}</p>}
        <div className="flex justify-end">
          <button type="button" onClick={add} disabled={busy || !name.trim()} className={primary} style={{ background: T.base }}>Add vendor</button>
        </div>
      </div>
    </RightSlidePanel>
  );
}
