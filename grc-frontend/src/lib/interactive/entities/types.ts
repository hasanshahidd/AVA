/**
 * Entity registry contract. An entity is "a kind of record a number can drill into": findings,
 * assets, discovered hosts, pentest runs... One file per entity under this folder, all registered in
 * index.ts. The Drill Drawer, <Drill>, PeekCard, SmartSearch and CSV export read ONLY this contract.
 */
import type { ReactNode } from 'react';
import type { DrillTarget, Filters } from '../filters';

export type EntityKey =
  | 'findings' | 'assets' | 'hosts' | 'riskAssets' | 'pentestRuns' | 'pentestFindings' | 'advisories'
  | 'agents' | 'connectors' | 'reports' | 'packages' | 'services' | 'cisRules' | 'users' | 'assetFindings'
  | 'cisAssets' | 'cisResults' | 'assetChanges' | 'critAssessments' | 'discoveryObservations' | 'scannerFindings'
  | 'telemetryAssets' | 'telemetryRecords' | 'searchResults';

export type FacetType = 'enum' | 'bool' | 'range' | 'text' | 'date';
export type FacetOption = { value: string; label: string; color?: string };
/** A filter this entity understands. `key` is the filter key in Filters, the URL and data-drill. */
export type Facet = {
  key: string; label: string; type: FacetType;
  options?: FacetOption[];                      // enum values; range presets (value = 'min..max')
  unit?: string;                                // range unit shown in chips: 'days', '%'
  trueLabel?: string; falseLabel?: string;      // bool wording in chips ("Internet-facing" / "Not internet-facing")
  hidden?: boolean;                             // an internal basis the user did not pick: never shown as a chip
  /** false = an id a drill sets (selected ids, a scan run, a CTEM scope): not offered in the "+ Filter" picker */
  pick?: false;
  /** text facets the picker lists values for: one value only (the server takes one) */
  single?: boolean;
  /** separator for several picked values of a text facet (default ',' = OR) */
  sep?: string;
  /** genuinely free text (title, description): the picker offers a "contains…" box, not a value list */
  free?: boolean;
};

export type CellCtx = { q: string };
export type Column<Row> = {
  key: string; label: string;
  width?: number | string; align?: 'left' | 'right';
  sort?: string;                                // server/whitelisted sort key; absent = not sortable
  render: (row: Row, ctx: CellCtx) => ReactNode;
  text: (row: Row) => string;                   // CSV cell + local search haystack
};

export type GroupBy = { key: string; label: string; facet?: string };   // facet the group key filters (default: same key)
export type GroupCount = { key: string; label: string; count: number };
export type FetchOpts = { skip: number; limit: number; sort?: string; q?: string; matchOn?: string[] };
export type Page<Row> = { rows: Row[]; total: number };

export type EntityDef<Row = any> = {
  key: EntityKey;
  label: string;                                // singular, lower case: "finding"
  plural: string;                               // "findings"
  implemented: boolean;                         // false = stub: <Drill> renders plain content, the drawer says so
  registerPath: string;                         // the module's full register page
  /** Register URL carrying these filters (namespace `f.`), search and sort — "Open in register". */
  toRegisterUrl: (filters: Filters, opts?: { q?: string; sort?: string }) => string;
  /** Rows + the TOTAL for the filters. The total must be on the same basis as the tile numbers. */
  fetch: (filters: Filters, opts: FetchOpts) => Promise<Page<Row>>;
  /** Counts per group for a groupBys key (drawer pivot, peek breakdown). Group `key` = that facet's filter value. */
  groups?: (filters: Filters, groupBy: string, opts?: { q?: string; matchOn?: string[] }) => Promise<GroupCount[]>;
  columns: Column<Row>[];
  rowKey: (row: Row) => string | number;
  rowHref?: (row: Row) => string | null;        // row click navigates here...
  rowDrill?: (row: Row) => DrillTarget | null;  // ...unless a deeper drill is offered (takes precedence)
  facets: Facet[];
  groupBys: GroupBy[];
  searchFields: { key: string; label: string }[];   // SmartSearch "Match on"
  defaultSort?: string;
  /** Optional: rows of the drawer can be ticked and sent to one action (e.g. Compare 2-6 assets).
      The drawer shows a checkbox per row and the action once `min`..`max` rows are ticked; `href` gets the row keys. */
  selectAction?: { label: string; min: number; max: number; href: (keys: (string | number)[]) => string };
  /** Human title for a filter set: "Critical findings · 8–30 days old". Falls back to a generic one. */
  title?: (filters: Filters) => string;
};

/** A registered-but-empty entity: the owning agent replaces the file's export with a real definition. */
export function stubEntity(key: EntityKey, label: string, plural: string, registerPath: string): EntityDef {
  const notYet = () => Promise.reject(new Error(`Entity "${key}" is not implemented yet (src/lib/interactive/entities/${key}.tsx).`));
  return {
    key, label, plural, registerPath, implemented: false,
    toRegisterUrl: () => registerPath,
    fetch: notYet, columns: [], rowKey: (r: any) => r?.id ?? '', facets: [], groupBys: [], searchFields: [],
  };
}
