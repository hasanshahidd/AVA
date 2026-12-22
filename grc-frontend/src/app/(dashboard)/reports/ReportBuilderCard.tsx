'use client';

// Custom Report Builder — the UI for the parameter-driven reporting engine
// (backend: grc/routers/reporting_router.py). The user picks a server dataset,
// ticks columns, adds typed filters, chooses CSV/XLSX, and Generate streams the
// file back (mirrors the SBP card's blob-download pattern). This slice wires only
// the datasets already registered server-side; it builds no new engine.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Table2, Download, Loader2, AlertCircle, Plus, X, BarChart3 } from 'lucide-react';
import { MultiSelectDropdown } from '@/components/ui';
import { assetsApi, reportingApi, type ReportDatasetMeta, type ReportFilter, type ReportFilterType } from '@/lib/api';
import type { ITAsset } from '@/types';
import type { BuilderLoadRequest, BuilderSnapshot } from '@/lib/reportingExtrasApi';
import ReportPreview, { type PreviewRequest } from './ReportPreview';
import { DATASET_LABELS, labelize } from './shared';
import DatasetPicker from './DatasetPicker';

const ACCENT = 'var(--color-base)';

const AVA_DATASETS = new Set(Object.keys(DATASET_LABELS));

// Download formats: only formatted files (owner, Nov 20: no CSV; a .csv can't carry
// bold / colours / column widths). An older saved CSV definition downloads as Excel.
const FORMATS = ['xlsx', 'pdf', 'html'] as const;
type BuilderFormat = (typeof FORMATS)[number];
const FORMAT_LABEL: Record<BuilderFormat, string> = { xlsx: 'Excel', pdf: 'PDF', html: 'HTML' };
const FORMAT_HINT: Record<BuilderFormat, string> = {
  xlsx: 'Spreadsheet: bold blue header, borders, sized columns, filters',
  pdf: 'Printable report',
  html: 'Report that opens in any browser',
};

// Report Builder asset categories, named by how Ava sees the asset.
const ASSET_CATEGORIES: { value: string; label: string }[] = [
  { value: 'credential', label: 'Credentialed: agent or login' },
  { value: 'uncredential', label: 'Uncredentialed: found on network, no login' },
  { value: 'easm', label: 'Internet-facing (EASM)' },
  { value: 'pci', label: 'PCI scope (cardholder data)' },
  { value: 'adhoc', label: 'AI Pentest targets (ad-hoc)' },
  { value: 'api', label: 'APIs (API catalogue)' },
];


// Asset names are often long URLs (repo / web pentest targets) that all share a
// `https://github.com/…` prefix, so the picker truncates them to the same text. Show
// the distinguishing part — the path (owner/repo) or host — first, so rows stay legible.
function readableAssetName(name: string): string {
  try {
    const u = new URL(name);
    const path = u.pathname.replace(/^\/+|\/+$/g, '');
    return path ? `${path} · ${u.hostname}` : u.hostname;
  } catch {
    return name;
  }
}

// Operators offered per filter UI-type — a safe subset of what the backend
// (_build_condition) accepts for each column kind.
const OPS: Record<ReportFilterType, { value: string; label: string }[]> = {
  text: [
    { value: 'contains', label: 'contains' },
    { value: 'eq', label: 'is' },
    { value: 'neq', label: 'is not' },
    { value: 'starts', label: 'starts with' },
  ],
  badge: [
    { value: 'eq', label: 'is' },
    { value: 'neq', label: 'is not' },
    { value: 'contains', label: 'contains' },
  ],
  number: [
    { value: 'eq', label: '=' },
    { value: 'neq', label: '≠' },
    { value: 'gt', label: '>' },
    { value: 'lt', label: '<' },
    { value: 'gte', label: '≥' },
    { value: 'lte', label: '≤' },
  ],
  date: [
    { value: 'on', label: 'on' },
    { value: 'before', label: 'before' },
    { value: 'after', label: 'after' },
  ],
};

type DraftFilter = { id: number; col: string; op: string; value: string };

const selectCls =
  'rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm text-[var(--color-text)] focus:border-[var(--color-base)] focus:outline-none';

// Optional hooks the Reports page uses to connect saved / scheduled reports to the builder.
// All three are optional, so the card behaves exactly as before when rendered bare.
export interface ReportBuilderCardProps {
  /** Adopt this definition (dataset, columns, filters, logic, format) — e.g. "Open in builder" on a saved report. */
  load?: BuilderLoadRequest | null;
  /** Called with the builder's current definition whenever it changes (null until the catalog loads). */
  onSnapshot?: (snapshot: BuilderSnapshot | null) => void;
  /** Extra controls (Save / Schedule), rendered in the bar next to "Download". */
  footerExtras?: React.ReactNode;
}

export default function ReportBuilderCard({ load, onSnapshot, footerExtras }: ReportBuilderCardProps = {}) {
  const { data, isLoading, isError } = useQuery({
    queryKey: ['reporting-datasets'],
    queryFn: async () => (await reportingApi.datasets()).data.datasets,
  });

  // Cyber-only: hide any GRC datasets the shared backend might expose.
  const datasets = useMemo<ReportDatasetMeta[]>(() => (data ?? []).filter((d) => AVA_DATASETS.has(d.key)), [data]);

  const [dataset, setDataset] = useState('');
  // ?asset_category=api (the APIs tab's "Report on APIs" link) starts with just that category
  const linkedCategory = useSearchParams()?.get('asset_category');
  const [assetCategories, setAssetCategories] = useState<string[]>(() =>
    linkedCategory && ASSET_CATEGORIES.some((c) => c.value === linkedCategory) ? [linkedCategory] : ['credential', 'uncredential', 'easm', 'pci']);
  const showScope = dataset === 'assets' || dataset === 'sbp_inventory' || dataset === 'vulnerabilities';
  // How Ava sees each asset, with the live count the report would include for it.
  const { data: categoryCounts } = useQuery({
    queryKey: ['report-asset-category-counts'],
    queryFn: async () => (await reportingApi.assetCategoryCounts()).data.counts,
    enabled: showScope,
  });
  const ASSET_CATEGORY_OPTIONS = useMemo(
    () =>
      ASSET_CATEGORIES.map(({ value, label }) => ({
        value,
        label: categoryCounts ? `${label} (${categoryCounts[value] ?? 0})` : label,
      })),
    [categoryCounts],
  );
  const [selectedCols, setSelectedCols] = useState<string[]>([]);
  const [filters, setFilters] = useState<DraftFilter[]>([]);
  const [logic, setLogic] = useState<'AND' | 'OR'>('AND');
  const [format, setFormat] = useState<BuilderFormat>('xlsx');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [preview, setPreview] = useState<PreviewRequest | null>(null);
  const previewNonce = useRef(0);  // bumped per "Update report" click so it always refetches

  const meta = useMemo(() => datasets.find((d) => d.key === dataset), [datasets, dataset]);

  // Explicit asset picker for every asset-based dataset; none picked = every asset. Kept
  // across dataset switches so one asset's SBP row, vulns, CIS results… can be pulled in turn.
  const showAssets = !!meta?.asset_scoped;
  const [assetIds, setAssetIds] = useState<string[]>([]);
  // The picker respects the category selection: when categories are shown, pull assets
  // scoped to them (so ad-hoc targets appear only when 'adhoc' is ticked), else all assets.
  const { data: assetList, isLoading: assetsLoading } = useQuery({
    queryKey: ['report-assets', showScope ? assetCategories.join(',') : 'all'],
    queryFn: async (): Promise<ITAsset[]> =>
      showScope
        ? ((await reportingApi.reportAssets(assetCategories)).data.assets as unknown as ITAsset[])
        : (await assetsApi.getAll({ limit: 2000 })).data,
    enabled: showAssets,
  });
  const assetOptions = useMemo(
    () =>
      (assetList ?? [])
        // CIS benchmarks run only on hosts we can log into (credentialed) or that run our agent —
        // never on sweep-only devices or EASM web names, so don't offer them for the CIS dataset.
        .filter((a: ITAsset) => dataset !== 'cis_results'
          || !['uncredential', 'easm'].includes(String((a as any).scan_mode || '')))
        .map((a: ITAsset) => ({
        value: String(a.id),
        label: [readableAssetName(a.name || `Asset ${a.id}`), a.ip_address || a.host_name].filter(Boolean).join(' · '),
      })),
    [assetList, dataset],
  );
  const pickedAssets = showAssets && assetIds.length ? assetIds.map(Number) : undefined;

  // Column options: each projected field, user-FK ids shown as their resolved name.
  const columnOptions = useMemo(() => {
    if (!meta) return [] as { value: string; label: string }[];
    return meta.fields.map((f) => {
      const key = meta.user_fields[f] ?? f;
      return { value: key, label: meta.labels?.[key] ?? labelize(key) };
    });
  }, [meta]);

  const filterCols = useMemo(() => (meta ? Object.keys(meta.filterable) : []), [meta]);

  // Pick a default dataset once the catalog loads.
  useEffect(() => {
    if (!dataset && datasets.length) {
      setDataset(datasets.find((d) => d.key === 'assets')?.key ?? datasets[0].key);
    }
  }, [datasets, dataset]);

  // A definition waiting for its dataset to become active (see the load effect below).
  const pendingLoad = useRef<BuilderSnapshot | null>(null);

  // Adopt a definition for `m`: keep only columns/filters that still exist in the catalog.
  const applySnapshot = useCallback((s: BuilderSnapshot, m: ReportDatasetMeta) => {
    const allCols = m.fields.map((f) => m.user_fields[f] ?? f);
    const valid = new Set(allCols);
    const cols = s.columns.filter((c) => valid.has(c));
    setSelectedCols(cols.length ? cols : allCols);
    setFilters(
      s.filters
        .filter((f) => f.col in m.filterable)
        .map((f, i) => ({ id: Date.now() + i, col: f.col, op: f.op, value: f.value == null ? '' : String(f.value) })),
    );
    setLogic(s.logic === 'OR' ? 'OR' : 'AND');
    setFormat(s.format === 'csv' ? 'xlsx' : s.format);
    setAssetIds((s.assetIds ?? []).map(String));
    if (s.assetCategories?.length) setAssetCategories(s.assetCategories);
    setErr(null);
  }, []);

  // Reset columns (all ticked) + filters whenever the dataset changes — unless a load
  // request is waiting for exactly this dataset, in which case that definition wins.
  useEffect(() => {
    if (!meta) return;
    const pending = pendingLoad.current;
    pendingLoad.current = null;
    if (pending && pending.dataset === meta.key) {
      applySnapshot(pending, meta);
      return;
    }
    setSelectedCols(meta.fields.map((f) => meta.user_fields[f] ?? f));
    setFilters([]);
    setErr(null);
  }, [meta, applySnapshot]);

  // External "load this definition" request (nonce changes on every request).
  useEffect(() => {
    if (!load) return;
    if (meta && meta.key === load.snapshot.dataset) {
      applySnapshot(load.snapshot, meta);
    } else {
      pendingLoad.current = load.snapshot;
      setDataset(load.snapshot.dataset);
    }
    // Only a new request should re-run this, not every catalog / state change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load?.nonce]);

  // Populate the dashboard canvas whenever the active dataset changes, using the
  // post-reset defaults (all columns, no filters) so a report is visible without a
  // click. Column / filter / category edits refresh it via the "Update report" button.
  useEffect(() => {
    if (!meta) return;
    setPreview({
      dataset: meta.key,
      label: DATASET_LABELS[meta.key] ?? labelize(meta.key),
      columns: meta.fields.map((f) => meta.user_fields[f] ?? f),
      filters: [],
      logic: 'AND',
      assetCategories:
        meta.key === 'assets' || meta.key === 'sbp_inventory' || meta.key === 'vulnerabilities'
          ? assetCategories
          : undefined,
      assetIds: pickedAssets,
      labels: meta.labels,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meta?.key]);

  // The filters the backend will actually receive (blank values are dropped, numbers coerced).
  const filterPayload = useMemo<ReportFilter[]>(
    () =>
      filters
        .filter((f) => f.col && f.value.trim() !== '')
        .map((f) => ({
          col: f.col,
          op: f.op,
          value: meta?.filterable[f.col] === 'number' ? Number(f.value) : f.value,
        })),
    [filters, meta],
  );

  // Tell the page what is configured right now (powers Save / Schedule).
  useEffect(() => {
    if (!onSnapshot) return;
    onSnapshot(
      meta
        ? {
            dataset, columns: selectedCols, filters: filterPayload, logic, format,
            assetIds: pickedAssets ?? [],
            assetCategories: showScope ? assetCategories : [],
          }
        : null,
    );
    // onSnapshot is a state setter on the page; the definition inputs are the real dependencies.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meta, dataset, selectedCols, filterPayload, logic, format, assetIds, assetCategories, showScope]);

  const addFilter = () => {
    if (!meta || !filterCols.length) return;
    const col = filterCols[0];
    const type = meta.filterable[col];
    setFilters((f) => [...f, { id: Date.now() + f.length, col, op: OPS[type][0].value, value: '' }]);
  };

  const patchFilter = (id: number, patch: Partial<DraftFilter>) =>
    setFilters((fs) =>
      fs.map((f) => {
        if (f.id !== id) return f;
        const next = { ...f, ...patch };
        // When the column changes, reset the operator to that type's default.
        if (patch.col && meta) next.op = OPS[meta.filterable[patch.col]][0].value;
        return next;
      }),
    );

  const removeFilter = (id: number) => setFilters((fs) => fs.filter((f) => f.id !== id));

  const runExport = async () => {
    if (!meta || busy) return;
    setBusy(true);
    setErr(null);
    try {
      const res = await reportingApi.exportReport({
        dataset,
        columns: selectedCols,
        filters: filterPayload,
        logic,
        format,
        asset_categories: showScope ? assetCategories : undefined,
        asset_ids: pickedAssets,
      });
      const today = new Date().toISOString().slice(0, 10);
      const url = URL.createObjectURL(res.data as Blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${dataset}-report-${today}.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      // Blob error bodies need decoding to surface the backend detail (e.g. 403).
      let msg = 'Export failed — please try again.';
      const blob = (e as { response?: { data?: unknown } })?.response?.data;
      if (blob instanceof Blob) {
        try {
          msg = JSON.parse(await blob.text())?.detail || msg;
        } catch {
          /* keep generic message */
        }
      }
      setErr(msg);
    } finally {
      setBusy(false);
    }
  };

  // One labelled control in the top bar. Every field grows to share the row, so the bar is
  // always one full row (no ragged gap), whatever controls the dataset shows.
  const field = (label: React.ReactNode, control: React.ReactNode, hint?: string) => (
    <div className="min-w-[160px] flex-1 basis-[160px]" title={hint}>
      <span className="mb-1 block truncate text-[11px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">
        {label}
      </span>
      {control}
    </div>
  );

  const updatePreview = () =>
    setPreview({
      dataset,
      label: DATASET_LABELS[dataset] ?? labelize(dataset),
      columns: selectedCols,
      filters: filterPayload,
      logic,
      assetCategories: showScope ? assetCategories : undefined,
      assetIds: pickedAssets,
      labels: meta?.labels,
      nonce: ++previewNonce.current,
    });

  // Any change to columns / categories / assets / filters re-runs the preview by itself
  // (it used to wait for a click, so unticking a category looked like it did nothing).
  // Debounced so typing a filter value doesn't fire a query per keystroke.
  const autoKey = JSON.stringify([selectedCols, filterPayload, logic, assetCategories, pickedAssets ?? null]);
  const firstAuto = useRef(true);
  useEffect(() => {
    if (firstAuto.current) { firstAuto.current = false; return; }  // dataset effect already loaded it
    if (!meta || !selectedCols.length) return;
    const t = setTimeout(updatePreview, 400);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoKey]);

  return (
    <div className="space-y-4">
      {/* ── Controls bar: one slim full-width strip above the dashboard ── */}
      <section className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] shadow-sm">
        {/* Header: title + every action on one line */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--color-border)] px-4 py-2.5">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 flex-none items-center justify-center rounded-lg"
              style={{ background: 'var(--color-base-soft)', color: ACCENT }}
            >
              <Table2 size={16} />
            </div>
            <h2 className="text-[14px] font-semibold text-[var(--color-text)]">Report Builder</h2>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {err && (
              <span className="flex items-center gap-1 text-[12px] text-[var(--color-danger)]">
                <AlertCircle size={13} /> {err}
              </span>
            )}
            <div
              className="inline-flex overflow-hidden rounded-lg border border-[var(--color-border)]"
              role="group"
              aria-label="Download format"
            >
              {FORMATS.map((fmt) => (
                <button
                  key={fmt}
                  onClick={() => setFormat(fmt)}
                  aria-pressed={format === fmt}
                  title={FORMAT_HINT[fmt]}
                  className="px-2.5 py-1.5 text-[12.5px] font-medium"
                  style={format === fmt ? { background: ACCENT, color: 'var(--color-on-base)' } : { color: 'var(--color-muted)' }}
                >
                  {FORMAT_LABEL[fmt]}
                </button>
              ))}
            </div>
            <button
              onClick={updatePreview} title="Re-read the latest data from the database"
              disabled={!selectedCols.length}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-1.5 text-sm font-semibold text-[var(--color-text)] hover:bg-[var(--color-subtle)] disabled:opacity-60"
            >
              <BarChart3 size={15} /> Update report
            </button>
            <button
              onClick={runExport}
              disabled={busy || !selectedCols.length}
              className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-semibold text-[var(--color-on-base)] disabled:opacity-60"
              style={{ background: ACCENT }}
            >
              {busy ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />}
              Download {FORMAT_LABEL[format]}
            </button>
            {footerExtras}
          </div>
        </div>

        {isLoading ? (
          <div className="flex items-center gap-2 px-4 py-3 text-sm text-[var(--color-muted)]">
            <Loader2 size={15} className="animate-spin" /> Loading datasets…
          </div>
        ) : isError || !datasets.length ? (
          <div className="flex items-center gap-2 px-4 py-3 text-sm text-[var(--color-danger)]">
            <AlertCircle size={15} /> Could not load the report catalog.
          </div>
        ) : (
          <>
            {/* Fields: dataset, columns, scope, assets, filters — they share the row evenly */}
            <div className="flex flex-wrap gap-3 px-4 py-3">
              {field(
                'Dataset',
                <DatasetPicker
                  value={dataset}
                  onChange={setDataset}
                  options={datasets.map((d) => ({ value: d.key, label: DATASET_LABELS[d.key] ?? labelize(d.key) }))}
                />,
              )}
              {field(
                `Columns (${selectedCols.length}/${columnOptions.length})`,
                <MultiSelectDropdown
                  title="Columns"
                  triggerVariant="input"
                  placeholder="Select columns…"
                  items={columnOptions}
                  selectedValues={selectedCols}
                  onApply={setSelectedCols}
                  forceSearch
                  triggerClassName="w-full"
                />,
              )}
              {showScope &&
                field(
                  <>Asset categories ({assetCategories.length}/{ASSET_CATEGORY_OPTIONS.length})
                    {assetCategories.includes('api') && <Link href="/assets?tab=apis" className="ml-1.5 normal-case text-[#005B96] hover:underline">API list</Link>}</>,
                  <MultiSelectDropdown
                    title="Asset categories"
                    triggerVariant="input"
                    placeholder="Select categories…"
                    items={ASSET_CATEGORY_OPTIONS}
                    selectedValues={assetCategories}
                    onApply={setAssetCategories}
                    triggerClassName="w-full"
                  />,
                  'How Ava sees each asset. Only ticked kinds are in the report; the number is how many assets each has.',
                )}
              {showAssets &&
                field(
                  `Assets (${assetIds.length ? `${assetIds.length} selected` : 'all'})`,
                  <MultiSelectDropdown
                    title="Assets"
                    triggerVariant="input"
                    placeholder={assetsLoading ? 'Loading assets…' : 'All assets'}
                    searchPlaceholder="Search name or IP"
                    items={assetOptions}
                    selectedValues={assetIds}
                    onApply={setAssetIds}
                    forceSearch
                    triggerClassName="w-full"
                  />,
                )}
              {field(
                `Filters (${filters.length})`,
                <button
                  onClick={addFilter}
                  disabled={!filterCols.length}
                  className={`${selectCls} inline-flex w-full items-center justify-between gap-2 disabled:opacity-60`}
                >
                  <span className="truncate text-[var(--color-muted)]">
                    {filters.length ? `${filters.length} filter${filters.length === 1 ? '' : 's'} below` : 'Every row'}
                  </span>
                  <span className="inline-flex flex-none items-center gap-1 font-medium text-[var(--color-text)]">
                    <Plus size={13} /> Add
                  </span>
                </button>,
              )}
            </div>

            {/* Filters, laid across the bar — only when there are some */}
            {filters.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--color-border)] px-4 py-2.5">
                {filters.length > 1 && (
                  <select
                    value={logic}
                    onChange={(e) => setLogic(e.target.value as 'AND' | 'OR')}
                    className={selectCls}
                    aria-label="Combine filters with AND or OR"
                  >
                    <option value="AND">Match all (AND)</option>
                    <option value="OR">Match any (OR)</option>
                  </select>
                )}
                {filters.map((f) => {
                  const type: ReportFilterType = meta?.filterable[f.col] ?? 'text';
                  return (
                    <div
                      key={f.id}
                      className="flex items-center gap-1.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-subtle)] p-1.5"
                    >
                      <select
                        value={f.col}
                        onChange={(e) => patchFilter(f.id, { col: e.target.value })}
                        className={selectCls}
                        aria-label="Filter column"
                      >
                        {filterCols.map((c) => (
                          <option key={c} value={c}>
                            {labelize(c)}
                          </option>
                        ))}
                      </select>
                      <select
                        value={f.op}
                        onChange={(e) => patchFilter(f.id, { op: e.target.value })}
                        className={selectCls}
                        aria-label="Filter operator"
                      >
                        {OPS[type].map((o) => (
                          <option key={o.value} value={o.value}>
                            {o.label}
                          </option>
                        ))}
                      </select>
                      <input
                        type={type === 'number' ? 'number' : type === 'date' ? 'date' : 'text'}
                        value={f.value}
                        onChange={(e) => patchFilter(f.id, { value: e.target.value })}
                        placeholder="value"
                        aria-label="Filter value"
                        className={`${selectCls} w-36`}
                      />
                      <button
                        onClick={() => removeFilter(f.id)}
                        className="flex-none rounded-lg p-1 text-[var(--color-muted)] hover:bg-[var(--color-surface)] hover:text-[var(--color-text)]"
                        aria-label="Remove filter"
                      >
                        <X size={14} />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </>
        )}
      </section>

      {/* ── Dashboard canvas: the visual report, full width ── */}
      <section className="min-w-0">
        {preview && meta ? (
          <ReportPreview req={preview} filterable={meta.filterable} onClose={() => setPreview(null)} />
        ) : (
          <div className="flex min-h-[360px] flex-col items-center justify-center rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface)] p-8 text-center">
            <BarChart3 size={30} className="text-[var(--color-muted)]" />
            <p className="mt-3 text-sm font-medium text-[var(--color-text)]">Your report dashboard appears here</p>
            <p className="mt-1 text-[13px] text-[var(--color-muted)]">
              Pick a dataset and filters above — the preview updates as you change them.
            </p>
          </div>
        )}
      </section>
    </div>
  );
}
