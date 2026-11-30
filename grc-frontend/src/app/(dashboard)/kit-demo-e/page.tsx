'use client';

/**
 * FIXTURE page for the in-page search bars whose lists have no rows in a local database
 * (no evidence, no control catalogue, no CIS scans, no ingest jobs, no AI traces).
 * Not linked from the navigation. Every row here is made up in this file; the search
 * definitions (lib/interactive/pageLists.ts), the bar, the filter function and the count
 * are the same ones the product pages use. Attachments and AI calls render the product's
 * own list component; the others render the shared definition in a plain table.
 */
import { ListBar, ListEmpty, SortBtn, cell, useListSearch, type ListDef } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { AI_RUNS, INGEST_JOBS, MAPPED_CONTROLS, PLUGIN_MAPPINGS, PLUGIN_RUNS, REVIEW_QUEUE, SCAN_ACTIVITY, SCAN_RUNS } from '@/lib/interactive/pageLists';
import AttachmentsPanel from '../assets/[id]/_tabs/AttachmentsPanel';
import { AiCallsList } from '../admin/ai-usage/_calls';
import { useState } from 'react';
import { EntitlementsTable, PositionsTable, posKey } from '../licenses/_components/RegisterTables';

/* eslint-disable @typescript-eslint/no-explicit-any */

const pick = <T,>(xs: readonly T[], i: number, step = 1) => xs[(i * step) % xs.length];
const rows = <T,>(n: number, make: (i: number) => T) => Array.from({ length: n }, (_, i) => make(i));
const day = (i: number) => `2026-11-${String(1 + (i % 27)).padStart(2, '0')}`;
const iso = (i: number) => `${day(i)}T${String(8 + (i % 10)).padStart(2, '0')}:${String((i * 7) % 60).padStart(2, '0')}:00Z`;

const HOSTS = ['fx-web-01', 'fx-web-02', 'fx-db-01', 'fx-dc-01', 'fx-app-03', 'fx-mail-01'];
const STATUS = ['passed', 'failed', 'failed', 'passed', 'error', 'passed'];
const RULES = ['Ensure password history is 24 or more', 'Ensure SSH root login is disabled', 'Ensure audit log storage size is configured', 'Ensure firewall is enabled on all profiles', 'Ensure TLS 1.0 is disabled', 'Ensure guest account is disabled', 'Ensure screen lock is 15 minutes or less'];
const FRAMEWORKS = ['ISO 27001', 'PCI DSS 4.0', 'NIST CSF 2.0', 'SBP ETGRM'];
const CATEGORIES = ['Access control', 'Logging', 'Network security', 'Cryptography', 'Asset management'];
const FEATURES = ['Rule classification', 'Finding triage', 'Asset OS detection', 'Report summary'];
const USERS = ['fx.amina', 'fx.bilal', 'fx.sara', null];
const MODELS = ['model-large', 'model-small'];

const FX = {
  attachments: rows(24, (i) => ({ id: i + 1, evidence_id: 100 + i, name: `${pick(['Firewall review', 'Backup attestation', 'Patch report', 'Pen-test summary', 'CIS scan export', 'Access recertification'], i)} ${day(i)}`, relationship_type: pick(['supports', 'validates', 'documents'], i) })),
  controls: rows(32, (i) => ({ id: i + 1, code: `${pick(['A', 'PR', 'ID', 'DE'], i)}.${5 + (i % 9)}.${1 + (i % 4)}`, name: `${pick(CATEGORIES, i)} control ${i + 1}`, category: pick(CATEGORIES, i), kind: pick(['internal', 'framework', 'legacy'], i), status: pick(['implemented', 'partially implemented', 'not implemented'], i, 2), coverage_status: pick(['covered', 'gap'], i, 3) })),
  pluginRuns: rows(40, (i) => ({ id: i + 1, asset_name: pick(HOSTS, i), connection_name: `ssh-${pick(HOSTS, i, 5)}`, status: pick(STATUS, i), result_summary: `${pick(RULES, i)}: ${pick(STATUS, i)}`, evidence_hash: (0x9e3779b1 * (i + 1) >>> 0).toString(16), trigger_type: pick(['manual', 'scheduled'], i), started_at: iso(i) })),
  pluginMappings: rows(20, (i) => ({ id: i + 1, framework_name: pick(FRAMEWORKS, i), control_code: `${pick(['A', 'Req', 'PR', 'ET'], i)}.${1 + (i % 12)}.${1 + (i % 5)}`, weight: 1 + (i % 3) })),
  ingestJobs: rows(22, (i) => ({ id: i + 1, original_filename: `CIS_${pick(['Windows_Server_2022', 'Ubuntu_22.04', 'RHEL_9', 'PostgreSQL_16', 'Cisco_IOS_17'], i)}_v${1 + (i % 3)}.0.pdf`, benchmark: pick(['Windows Server 2022', 'Ubuntu 22.04', 'RHEL 9', 'PostgreSQL 16', 'Cisco IOS 17'], i), status: pick(['completed', 'completed', 'failed', 'running'], i), error: i % 4 === 2 ? 'Could not read page 12' : null })),
  reviewQueue: rows(36, (i) => ({ id: i + 1, rule_id: `${1 + (i % 9)}.${1 + (i % 7)}.${1 + (i % 5)}`, title: pick(RULES, i), benchmark: pick(['Windows Server 2022', 'Ubuntu 22.04', 'RHEL 9'], i), severity: pick(['high', 'medium', 'low'], i), runner_type: pick(['ssh', 'winrm', 'manual'], i, 2) })),
  aiRuns: rows(30, (i) => ({ id: `fx-${i + 1}`, feature: pick(FEATURES, i), status: pick(['success', 'success', 'error'], i), model: pick(MODELS, i), user_name: pick(USERS, i) ?? 'System', started_at: iso(i), total_tokens: 400 + ((i * 137) % 3000) })),
  aiCalls: rows(45, (i) => ({ id: i + 1, occurred_at: iso(i), username: pick(USERS, i), module_key: pick(['assets', 'vulnerabilities', 'compliance'], i), feature_key: pick(FEATURES, i).toLowerCase().replace(/ /g, '_'), model: pick(MODELS, i), status: pick(['success', 'success', 'success', 'error'], i), endpoint: '/fixture', total_tokens: 250 + ((i * 211) % 4000) })),
  scanRuns: rows(50, (i) => ({ id: i + 1, plugin_title: pick(RULES, i), result_summary: `Checked on ${pick(HOSTS, 0)}: ${pick(STATUS, i)}`, status: pick(STATUS, i), started_at: iso(i % 3) })),
  scanActivity: rows(20, (i) => ({ id: `s-${i + 1}`, startedAt: Date.parse(iso(i)), when: new Date(iso(i)).toLocaleString(), outcome: i === 0 ? 'running' : 'completed', passed: 300 + ((i * 17) % 90), failed: (i * 13) % 40, error: i % 5 === 0 ? 3 : 0 })),
};

const PRODUCTS = ['Windows Server 2022', 'SQL Server 2022', 'Office LTSC', 'Acrobat Pro', 'Visio'];
const LIC = {
  positions: PRODUCTS.map((product, i) => {
    const consumed = 3 + i * 2;
    return { publisher: i < 3 ? 'Microsoft' : i === 3 ? 'Adobe' : 'Microsoft', product, edition: null, license_metric: 'per_device', entitled: 6 + i, consumed, position: 6 + i - consumed, status: 6 + i >= consumed ? 'compliant' : 'over_deployed', nearest_expiry: null, measured: true, consuming_assets_total: consumed, consuming_assets: rows(consumed, (k) => ({ asset_id: 9000 + i * 20 + k, name: `fx-host-${i + 1}-${k + 1}` })) };
  }),
};
const LIC_ENT = rows(20, (i) => { const p = LIC.positions[i % 5]; return { id: i + 1, publisher: p.publisher, product: p.product, edition: null, license_type: 'perpetual', license_metric: 'per_device', total_quantity: 1 + (i % 4), consumed: p.consumed, position: p.position, status: p.status, product_entitled: p.entitled, measured: true, unit_cost: null, currency: 'USD' }; });

function LicenceDrill() {
  const [open, setOpen] = useState<{ product: string; key: string } | null>(null);
  return (
    <section className="rounded-[12px] border border-[#E2E5EC] bg-white" data-fixture="licences">
      <header className="flex flex-wrap items-center gap-2 border-b border-[#F1F3F7] px-4 py-2.5">
        <h2 className="m-0 text-[13px] font-semibold text-[#0F172A]">Licence entitlements: Consumed opens the consuming assets</h2><Tag />
        <span className="text-[11px] text-[#94A3B8]">product page: Licences (the product&apos;s own two tables; the page itself switches view and puts the product in the URL)</span>
      </header>
      <div className="max-h-[260px] overflow-auto">
        <EntitlementsTable rows={LIC_ENT as any} sort={{ key: 'status', dir: 'asc' } as any} onSort={noop} canEdit={false} canDelete={false} deletingId={null} onOpen={noop} onDelete={noop}
          onConsumed={(e) => setOpen({ product: e.product, key: posKey(e) })} />
      </div>
      {open && (
        <div className="border-t border-[#E2E5EC]">
          <p className="m-0 px-4 py-2 text-[12px] text-[#334155]">License position of <b>{open.product}</b> and the assets consuming it</p>
          <PositionsTable key={open.key} openKey={open.key} rows={LIC.positions.filter((p) => p.product === open.product) as any} currency="USD" />
        </div>
      )}
    </section>
  );
}

const TH = 'border-b border-[#E2E5EC] bg-[#F8FAFC] px-3 py-1.5 text-left text-[10.5px] font-semibold uppercase tracking-[0.04em] text-[#64748B]';
const TD = 'border-b border-[#F1F3F7] px-3 py-1.5 text-[12px] text-[#334155]';

const noop = () => {};

function Tag() {
  return <span className="rounded-[5px] bg-[#FEF3C7] px-1.5 py-[1px] text-[10px] font-bold uppercase tracking-[0.05em] text-[#92400E]">fixture</span>;
}

/** The shared definition in a plain table: same bar, same filter, same count as the product page. */
function FixtureList({ title, where, def, data }: { title: string; where: string; def: ListDef<any>; data: any[] }) {
  const L = useListSearch(def, data);
  return (
    <section className="rounded-[12px] border border-[#E2E5EC] bg-white" data-fixture={def.key}>
      <header className="flex flex-wrap items-center gap-2 border-b border-[#F1F3F7] px-4 py-2.5">
        <h2 className="m-0 text-[13px] font-semibold text-[#0F172A]">{title}</h2><Tag />
        <span className="text-[11px] text-[#94A3B8]">product page: {where}</span>
      </header>
      <div className="px-4 py-2.5">
        <ListBar def={def} list={L} sortMenu />
        <ListEmpty def={def} list={L} />
      </div>
      <div className="max-h-[300px] overflow-auto" ref={L.box}>
        <table className="w-full border-separate border-spacing-0">
          <thead className="sticky top-0"><tr>{def.fields.map((f) => <th key={f.key} className={TH}><SortBtn list={L} k={f.key}>{f.label}</SortBtn></th>)}</tr></thead>
          <tbody>
            {L.rows.map((r: any) => (
              <tr key={r.id} data-fixture-row>{def.fields.map((f) => <td key={f.key} className={TD}><Mark text={cell(f.get(r))} q={L.q} /></td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export default function KitDemoE() {
  return (
    <div className="mx-auto flex max-w-[1180px] flex-col gap-4 pb-10">
      <div className="rounded-[12px] border border-[#FCD34D] bg-[#FFFBEB] px-4 py-3 text-[12.5px] text-[#78350F]">
        <b>Fixture data.</b> Every row on this page is made up in the page file and is not in the database. The page exists only to exercise the
        search bars of lists that are empty in a local install; it is not linked from the navigation.
      </div>

      <section data-fixture="attachments">
        <div className="mb-1.5 flex items-center gap-2"><h2 className="m-0 text-[13px] font-semibold text-[#0F172A]">Evidence attached to an asset</h2><Tag /><span className="text-[11px] text-[#94A3B8]">product page: asset › Attachments (the product&apos;s own panel)</span></div>
        <AttachmentsPanel asset={{ linked_evidence: FX.attachments }} allEvidence={[]} evidenceLoading={false} onLinkEvidence={noop} isLinking={false} onUnlinkEvidence={noop} isUnlinking />
      </section>

      <FixtureList title="Controls mapped to an asset" where="asset › Risks & controls" def={MAPPED_CONTROLS} data={FX.controls} />
      <FixtureList title="Run history of a rule" where="CIS › rule detail" def={PLUGIN_RUNS} data={FX.pluginRuns} />
      <FixtureList title="Controls a rule is mapped to" where="CIS › rule detail" def={PLUGIN_MAPPINGS} data={FX.pluginMappings} />
      <FixtureList title="Benchmark ingest jobs" where="CIS › Ingest" def={INGEST_JOBS} data={FX.ingestJobs} />
      <FixtureList title="Rules waiting for review" where="CIS › Ingest › review queue" def={REVIEW_QUEUE} data={FX.reviewQueue} />
      <FixtureList title="AI runs" where="Administration › Usage monitoring" def={AI_RUNS} data={FX.aiRuns} />
      <FixtureList title="Rule results of an asset's scans" where="asset › Compliance › Scan sessions" def={SCAN_RUNS} data={FX.scanRuns} />
      <FixtureList title="Scan activity of an asset" where="asset › Compliance › Activity" def={SCAN_ACTIVITY} data={FX.scanActivity} />

      <LicenceDrill />

      <section data-fixture="ai-calls">
        <div className="flex items-center gap-2"><h2 className="m-0 text-[13px] font-semibold text-[#0F172A]">AI calls behind a token-usage figure</h2><Tag /><span className="text-[11px] text-[#94A3B8]">product page: Administration › Token usage (the product&apos;s own list)</span></div>
        <AiCallsList title="AI calls of a module (fixture)" rows={FX.aiCalls} total={FX.aiCalls.length} />
      </section>
    </div>
  );
}
