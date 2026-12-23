/** Data protection API (/data-protection, backend modules/data_protection): what CAIVA hides, where, the browser
 *  guard (policy, keys, set-up, events) and the test box. View: assets:ai_governance:view; changes: can_edit. Private. */
import apiClient from '@/lib/api';

export { errText } from '@/components/ai/ui';
export { parseDomains, segments } from './_pure';

/** 409: someone else changed these settings after they were loaded. */
export const isConflict = (e: unknown) => (e as { response?: { status?: number } } | null)?.response?.status === 409;

export type KindKey = 'secret' | 'card' | 'cnic' | 'iban' | 'ntn' | 'passport' | 'ssn' | 'email' | 'person';
export type BrowserKind = Exclude<KindKey, 'person'>;
export type RuleMode = 'off' | 'warn' | 'block';
export type BrowserAction = 'block' | 'warn' | 'allow';
export type EventAction = 'blocked' | 'warned' | 'masked' | 'sent_anyway' | 'cancelled';

export type Kind = { key: KindKey; label: string; example: string; masked: string; browser: boolean; always_on: boolean };
export type Limits = {
  retention_min_days: number; retention_max_days: number; payload_retention_min_days: number; payload_retention_max_days: number;
};
export type GatewayBody = { capture: boolean; pii_mask: boolean; retention_days: number; payload_retention_days: number };
export type ObservabilityBody = { capture_text: boolean; pii_mask: boolean; retention_days: number; payload_retention_days: number; data_leak_rule: boolean };
export type BrowserBody = {
  enabled: boolean; rules: Record<BrowserKind, RuleMode>; allow_send_anyway: boolean; mask_option: boolean; message: string;
  sites: 'all_ai' | 'listed'; extra_sites: string[]; skip_sites: string[];
};
export type BrowserPolicy = BrowserBody & {
  /** extension keys not revoked */
  active_keys: number;
  ai_sites_count?: number;
};

/** A place's settings version: sent back as base_version on a change, so a change someone else made in between is
 *  refused (409) instead of being overwritten. */
export type Version = string | number;
type Versioned = { version?: Version };
type Based = { base_version?: Version };

/** A count the server could not work out comes back null: shown as "—", never as 0. */
type N = number | null;
export type DataProtection = {
  can_edit: boolean;
  kinds: Kind[];
  places: {
    gateway: GatewayBody & Versioned & { limits: Limits };
    observability: ObservabilityBody & Versioned & { limits: Limits };
    helpdesk: { always_on: true; note: string; kinds?: KindKey[] };
    browser: BrowserPolicy & Versioned;
  };
  counts_7d: {
    gateway: { masked: N; blocked: N } | null;
    observability: { rule_hits: N } | null;
    browser: { warned: N; blocked: N; masked: N; sent_anyway: N } | null;
  };
};

export type TestHit = { kind: KindKey; label: string; start: number; end: number };
export type TestResult = { masked: string; hits: TestHit[]; counts: Partial<Record<KindKey, number>>; browser_action: BrowserAction };

export type BrowserKey = {
  id: number; name: string; prefix: string; last4: string | null; state: 'active' | 'revoked';
  created_at: string | null; last_used_at: string | null; revoked_at: string | null;
};
export type IssuedKey = BrowserKey & { key: string };

export type BrowserEvent = {
  id: number; at: string; site: string; kinds: Partial<Record<BrowserKind, number>>; action: EventAction;
  trigger: 'paste' | 'send' | 'drop'; device: string | null; user: string | null; browser: string | null; ext_version: string | null;
};
export type DayRow = { day: string } & Partial<Record<EventAction, number>>;
export type EventPage = {
  rows: BrowserEvent[]; total: number; page: number; size: number; days: number;
  /** more events than the server reads for one list (newest 20,000): totals are of those */
  capped: boolean;
  summary: {
    by_action: Partial<Record<EventAction, number>>; by_kind: Partial<Record<BrowserKind, number>>;
    by_site: { site: string; n: number }[]; by_person: { user: string; n: number }[]; per_day: DayRow[];
  };
};
export type EventFilters = { days: number; action?: string; kind?: string; site?: string; q?: string; page: number; size: number };

export type Setup = { server_url_hint: string; chrome_policy_json: unknown; edge_policy_json: unknown; extension_id_note: string };

const B = '/data-protection';
export const QK = {
  all: ['data-protection'] as const,
  main: ['data-protection', 'main'] as const,
  keys: ['data-protection', 'browser-keys'] as const,
  setup: ['data-protection', 'browser-setup'] as const,
  events: (f: EventFilters) => ['data-protection', 'browser-events', f] as const,
};

export const getMain = async () => (await apiClient.get<DataProtection>(B)).data;
export const putGateway = async (body: GatewayBody & Based) => (await apiClient.put<DataProtection>(`${B}/gateway`, body)).data;
export const putObservability = async (body: ObservabilityBody & Based) => (await apiClient.put<DataProtection>(`${B}/observability`, body)).data;
export const putBrowser = async (body: BrowserBody & Based) => (await apiClient.put<DataProtection>(`${B}/browser`, body)).data;
export const runTest = async (text: string) => (await apiClient.post<TestResult>(`${B}/test`, { text })).data;

export const getKeys = async () => (await apiClient.get<{ keys: BrowserKey[]; can_edit: boolean }>(`${B}/browser/keys`)).data;
export const createKey = async (name: string) => (await apiClient.post<IssuedKey>(`${B}/browser/keys`, { name })).data;
export const revokeKey = async (id: number) => (await apiClient.post(`${B}/browser/keys/${id}/revoke`)).data;
export const getSetup = async () => (await apiClient.get<Setup>(`${B}/browser/setup`)).data;
export const getEvents = async (f: EventFilters) => {
  const params = Object.fromEntries(Object.entries(f).filter(([, v]) => v !== '' && v != null));
  return (await apiClient.get<EventPage>(`${B}/browser/events`, { params })).data;
};
/** The extension as a zip (needs the user's sign-in, so fetched as a blob rather than a plain link). */
export async function downloadExtension() {
  const r = await apiClient.get(`${B}/browser/extension.zip`, { responseType: 'blob' });
  const url = URL.createObjectURL(r.data as Blob);
  Object.assign(document.createElement('a'), { href: url, download: 'caiva-data-guard.zip' }).click();
  URL.revokeObjectURL(url);
}

export const BROWSER_KINDS: BrowserKind[] = ['secret', 'card', 'cnic', 'iban', 'ntn', 'passport', 'ssn', 'email'];
/** What Help Desk AI masks on its own (helpdesk_native/rca/rca/redaction.py ALWAYS_MASKED): always on, not a setting. */
export const HELPDESK_KINDS: KindKey[] = ['secret', 'card', 'iban', 'email'];   // fallback when the server sends no list
export const MODE_LABEL: Record<RuleMode, string> = { off: 'Off', warn: 'Warn', block: 'Block' };
export const ACTION_LABEL: Record<EventAction, string> = {
  blocked: 'Blocked', warned: 'Warned', masked: 'Masked, then sent', sent_anyway: 'Sent anyway', cancelled: 'Cancelled',
};
export const TRIGGER_LABEL: Record<BrowserEvent['trigger'], string> = { paste: 'Paste', send: 'Send', drop: 'Drag and drop' };
export const MESSAGE_MAX = 300;
export const TEST_MAX = 20_000;
