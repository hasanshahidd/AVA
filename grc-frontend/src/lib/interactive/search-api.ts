/**
 * Global search + Explore API (backend/grc/modules/global_search). Guide: docs/interactive/SEARCH.md
 *
 *   globalSearch(q, scope)        GET  /search/global   the Ctrl+K palette
 *   explore({ q | query, ... })   POST /search/explore  the Explore page (/search)
 *   searchSchema()                GET  /search/schema   entities, fields, operators, relations
 *   exploreHref(text)             the URL other modules link to: /search?q=<query text>
 */
import apiClient from '@/lib/api';
import type { DrillTarget } from './filters';

export type Cond = { field: string; op: string; value: string | number | boolean; not?: boolean; vop?: string; version?: string };
export type QNode = { where: Cond[]; q: string; relations: QRel[] };
export type QRel = QNode & { rel: string; mode: 'have' | 'not_have' };
export type QTree = QNode & { entity: string };

/** "12 assets" on a row: the count, the query that lists them, and a Drill Drawer target when the drawer shows the same total. */
export type Relation = { rel: string; count: number; label: string; q: string; drill?: DrillTarget; note?: string | null };
export type Hit = {
  type: string; id: string | number; title: string; subtitle: string; href: string; sev?: string | null;
  cells?: Record<string, string>; relations: Relation[];
};
export type HitGroup = { key: string; label: string; total: number; q: string | null; words?: string; page: string; hits: Hit[] };
export type GlobalResult = { q: string; type: string | null; groups: HitGroup[]; skipped: { key: string; reason: string }[]; detected: { key: string; value: string }[]; took_ms: number };

export type FacetValue = { value: string; count: number; cond: Cond };
export type ExploreResult = {
  query: QTree; text: string; entity: string; total: number; sort: string; rows: Hit[];
  words: string;                 // the whole query as a sentence, relation by relation
  counting: string;              // what `total` counts, in words: "open findings", "assets"
  facets?: { key: string; label: string; group: string; values: FacetValue[] }[];
  pivots?: { rel: string; label: string; count: number; q: string | null }[];
  group_by?: string; groups?: FacetValue[]; took_ms: number;
};

export type SchemaField = { key: string; label: string; type: 'text' | 'enum' | 'bool' | 'number' | 'version' | 'pkg' | 'ip'; ops: string[]; options: string[]; aliases: string[]; group: string; hint: string; facet: boolean };
export type SchemaEntity = {
  key: string; label: string; plural: string; page: string; kit: string | null; default_sort: string; sorts: string[];
  columns: { key: string; label: string }[]; relations: { key: string; label: string }[]; fields: SchemaField[];
};
export type Schema = { entities: SchemaEntity[]; palette: string[] };

export const globalSearch = async (q: string, scope?: string | null, signal?: AbortSignal, limit?: number) =>
  (await apiClient.get('/search/global', { params: { q, ...(scope ? { scope } : {}), ...(limit ? { limit } : {}) }, signal })).data as GlobalResult;

/** Sent when the palette opens: the server loads the caller's modules so the first keystroke is fast. */
export const warmSearch = () => { apiClient.get('/search/global', { params: { warm: true } }).catch(() => undefined); };

export const explore = async (body: { q?: string; query?: QTree; sort?: string; group_by?: string; skip?: number; limit?: number; extras?: boolean }, signal?: AbortSignal) =>
  (await apiClient.post('/search/explore', body, { signal })).data as ExploreResult;

export const searchSchema = async () => (await apiClient.get('/search/schema')).data as Schema;

/** The Filters panel: the caller's record types and the filter values present in the tenant's data, with counts. */
export const searchFilters = async () => (await apiClient.get('/search/filters')).data as import('./searchFilters').FilterCatalogue;

/** Help Desk tickets through the Help Desk's own list API (read-only; a 403 simply means "no group"). */
export type TicketHit = { name: string; subject: string; status?: string | null; priority?: string | null; process?: string | null };
export const searchTickets = async (q: string, signal?: AbortSignal) =>
  ((await apiClient.get('/helpdesk/tickets', { params: { q }, signal })).data?.tickets ?? []) as TicketHit[];

/** The Explore URL. This is the public link format: /search?q=<query text>[&sort=][&group=] */
export const exploreHref = (text: string, extra: Record<string, string> = {}) =>
  `/search?${new URLSearchParams({ q: text, ...extra }).toString()}`;

/** The message the backend wrote for a rejected query (400 / 403), or a generic one. */
export const searchError = (e: unknown): string => {
  const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof d === 'string' ? d : 'The search could not be run.';
};
