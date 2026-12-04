// What differs between two versions of a workflow (layout ignored). Pure, so it can be unit-checked.
import type { WfGraph, WfNode } from './workflowsApi';

export interface VersionDiff { added: string[]; removed: string[]; changed: string[]; links: boolean; trigger: boolean; name: boolean }

const nodeKey = (n: WfNode) => JSON.stringify({ t: n.type, l: n.label ?? '', c: n.config ?? {} });
const edgeSet = (g?: WfGraph) => new Set((g?.edges ?? []).map((e) => `${e.source}>${e.label}>${e.target}`));

/** What differs between an old version and the current workflow (positions/layout ignored). */
export function diffVersions(
  old: { name: string; trigger_type: string; trigger_event: string | null; schedule_cron: string | null; graph?: WfGraph; trigger_filter?: unknown },
  cur: { name: string; trigger_type: string; trigger_event: string | null; schedule_cron: string | null; graph?: WfGraph; trigger_filter?: unknown },
): VersionDiff {
  const a = new Map((old.graph?.nodes ?? []).map((n) => [n.id, n]));
  const b = new Map((cur.graph?.nodes ?? []).map((n) => [n.id, n]));
  const label = (n: WfNode) => n.label || n.type;
  const ea = edgeSet(old.graph);
  const eb = edgeSet(cur.graph);
  return {
    added: Array.from(b.values()).filter((n) => !a.has(n.id)).map(label),
    removed: Array.from(a.values()).filter((n) => !b.has(n.id)).map(label),
    changed: Array.from(b.values()).filter((n) => a.has(n.id) && nodeKey(a.get(n.id)!) !== nodeKey(n)).map(label),
    links: ea.size !== eb.size || Array.from(ea).some((e) => !eb.has(e)),
    trigger: old.trigger_type !== cur.trigger_type || old.trigger_event !== cur.trigger_event
      || old.schedule_cron !== cur.schedule_cron || JSON.stringify(old.trigger_filter ?? {}) !== JSON.stringify(cur.trigger_filter ?? {}),
    name: old.name !== cur.name,
  };
}
