/**
 * aiCalls - the AI guardrail audit records (GET /admin/ai-guardrails/events, last 90 days).
 *
 * Filter keys: days (range, days ago) · decision · feature · guardrail · action · hit (`<guardrail>:<action>`) ·
 * day (YYYY-MM-DD) · user · confidence · has_cost · has_tokens. Register: /admin/ai-guardrails/activity.
 */
import { FEATURE_LABELS, GUARD_FACETS, GUARD_GET, GUARDRAIL_LABELS, loadGuardEvents, type GuardEvent } from '../aiGuardrails';
import { localEntity } from '../localEntity';
import { utc } from '../tokens';
import { Muted, Two, time, words } from './_cShared';

const when = (iso: string) => utc(iso)?.toISOString().slice(0, 16).replace('T', ' ') ?? '';
const RESULT: Record<string, { label: string; c: string; bg: string }> = {
  blocked: { label: 'Blocked', c: '#991B1B', bg: '#FDECEC' }, redacted: { label: 'Hidden parts', c: '#92400E', bg: '#FEF4E4' },
  warned: { label: 'Warned', c: '#854D0E', bg: '#FEF9C3' }, allowed: { label: 'Passed', c: '#065F46', bg: '#E7F6EF' },
};
const what = (r: GuardEvent) => r.hits.length
  ? r.hits.map((h) => `${GUARDRAIL_LABELS[h.guardrail] ?? h.guardrail}: ${h.action} - ${h.detail}`).join('; ')
  : 'No guardrail had to act';
const hitLabel = (v: string) => { const [g, a] = v.split(':'); return `${GUARDRAIL_LABELS[g] ?? g} (${a})`; };

export default localEntity<GuardEvent>({
  key: 'aiCalls', label: 'AI call record', plural: 'AI call records', registerPath: '/admin/ai-guardrails/activity',
  load: loadGuardEvents,
  facets: GUARD_FACETS, get: GUARD_GET,
  rowKey: (r) => r.id,
  defaultSort: '-when',
  sorts: { when: (a, b) => time(a.occurred_at) - time(b.occurred_at), tokens: (a, b) => a.tokens - b.tokens, cost: (a, b) => (a.cost ?? 0) - (b.cost ?? 0) },
  groupBys: [{ key: 'decision', label: 'Result' }, { key: 'feature', label: 'AI feature' }, { key: 'guardrail', label: 'Guardrail' },
    { key: 'action', label: 'Guardrail action' }, { key: 'day', label: 'Day' }, { key: 'user', label: 'User' }],
  groupLabel: (key, by) => by === 'feature' ? (FEATURE_LABELS[key] ?? key) : by === 'guardrail' ? (GUARDRAIL_LABELS[key] ?? key)
    : by === 'hit' ? hitLabel(key) : by === 'decision' ? (RESULT[key]?.label ?? key) : key === 'none' ? 'Not set' : key.charAt(0).toUpperCase() + key.slice(1),
  searchFields: [{ key: 'feature', label: 'AI feature' }, { key: 'user', label: 'User' }, { key: 'detail', label: 'What happened' }, { key: 'model', label: 'Model' }],
  title: (f) => ['AI call records', f.decision && words(f.decision, (x) => RESULT[x]?.label ?? x), f.feature && words(f.feature, (x) => FEATURE_LABELS[x] ?? x),
    f.guardrail && words(f.guardrail, (x) => GUARDRAIL_LABELS[x] ?? x), f.action && `Action: ${words(f.action)}`, f.hit && words(f.hit, hitLabel),
    f.day && `On ${f.day}`, f.user && `User: ${words(f.user, (x) => x)}`, f.confidence && `Confidence: ${words(f.confidence)}`,
    f.has_cost && (f.has_cost === '1' ? 'With a cost' : 'No cost'), f.has_tokens && (f.has_tokens === '1' ? 'Used tokens' : 'No tokens')].filter(Boolean).join(' · '),
  columns: [
    { key: 'when', label: 'When (UTC)', width: 112, sort: 'when', text: (r) => when(r.occurred_at), render: (r) => <Muted>{when(r.occurred_at)}</Muted> },
    { key: 'feature', label: 'AI feature', text: (r) => FEATURE_LABELS[r.feature] ?? r.feature,
      render: (r, { q }) => <Two a={FEATURE_LABELS[r.feature] ?? r.feature} b={r.user ? `by ${r.user}` : 'background job'} q={q} /> },
    { key: 'result', label: 'Result', width: 92, text: (r) => RESULT[r.decision]?.label ?? r.decision, render: (r) => {
      const t = RESULT[r.decision] ?? RESULT.allowed;
      return <span className="inline-block whitespace-nowrap rounded-[5px] px-1.5 py-[1px] text-[11px] font-semibold" style={{ background: t.bg, color: t.c }}>{t.label}</span>;
    } },
    { key: 'what', label: 'What happened', text: what, render: (r) => <span className="block whitespace-normal break-words text-[11.5px] text-[#334155]">{what(r)}</span> },
    { key: 'tokens', label: 'Tokens', width: 64, align: 'right', sort: 'tokens', text: (r) => String(r.tokens), render: (r) => <Muted>{r.tokens.toLocaleString()}</Muted> },
    { key: 'cost', label: 'Cost', width: 70, align: 'right', sort: 'cost', text: (r) => (r.cost == null ? '' : r.cost.toFixed(4)),
      render: (r) => <Muted>{r.cost == null ? 'not priced' : `$${r.cost.toFixed(4)}`}</Muted> },
  ],
});
