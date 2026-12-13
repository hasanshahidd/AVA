// Patch lists for an asset's Security telemetry: every installed Windows update and
// every pending Linux security update, as table rows.

export type WindowsPatchRow = {
  id: string; type: string; installed: string;
  /** Windows' own name for it (update history), '' when Windows records none */
  name: string;
  /** what kind of update: Cumulative update / .NET / Defender / … ('' when nothing says) */
  kind: string;
  /** install attempts Windows recorded as failed */
  failed: number;
};
export type UpdateHistoryRow = { kb: string; title: string; date: string; result: string; ok: boolean; kind: string; url: string; times: number };
export type LinuxPendingRow = { name: string; installed: string; available: string; from: string; severity: string };

/** Windows' Get-HotFix date ("12/09/2026 00:00:00") as 2026-12-09; anything else as given. */
export const patchDate = (s: unknown) => String(s ?? '').replace(/^(\d\d)\/(\d\d)\/(\d{4}).*/, '$3-$1-$2').trim();

/** Microsoft Update Catalog search for one KB. */
export const catalogUrl = (kb: string) => `https://www.catalog.update.microsoft.com/Search.aspx?q=${encodeURIComponent(kb)}`;

// Windows Update history result codes (IUpdateHistoryEntry.ResultCode)
const RESULT: Record<number, string> = { 0: 'Not started', 1: 'In progress', 2: 'Installed', 3: 'Installed with errors', 4: 'Failed', 5: 'Cancelled' };
const TITLE_KIND: [RegExp, string][] = [
  [/Security Intelligence Update|Defender Antivirus|Windows Security platform/i, 'Defender'],
  [/Malicious Software Removal/i, 'Malware removal tool'],
  [/\.NET/i, '.NET'],
  [/Servicing Stack/i, 'Servicing stack'],
  [/Cumulative Update/i, 'Cumulative update'],
  [/Feature update|^Windows 1\d, version/i, 'Feature update'],
  [/Critical Update/i, 'Critical update'],
  [/Driver|^[^-]+ - [A-Za-z][\w ]* - \d[\d.]*$/i, 'Driver'],   // Windows names drivers "Vendor - Class - version"
  [/^9[A-Z0-9]{11}-/, 'Store app'],
];
// Component-store package name (CBS) -> kind, for KBs Windows' history doesn't name
const PACKAGE_KIND: [RegExp, string][] = [[/^RollupFix/i, 'Cumulative update'], [/^DotNetRollup/i, '.NET'], [/^ServicingStack/i, 'Servicing stack'], [/^KB\d+/i, 'Standalone update']];

/** What kind of update a title / component-store package is ('' when neither says). */
export function updateKind(title?: string, pkg?: string): string {
  const t = String(title || ''), p = String(pkg || '');
  return (t && TITLE_KIND.find(([re]) => re.test(t))?.[1]) || (p && PACKAGE_KIND.find(([re]) => re.test(p))?.[1]) || '';
}

/** Windows' update history (the `update_history` section), newest first, identical repeats folded into `times`. */
export function updateHistoryRows(uh: any): UpdateHistoryRow[] {
  const pk = uh?.packages && typeof uh.packages === 'object' ? uh.packages : {};
  const byKey = new Map<string, UpdateHistoryRow>();
  for (const h of Array.isArray(uh?.history) ? uh.history : []) {
    if (!h || !h.title) continue;
    const code = Number(h.result);
    const result = Number(h.op) === 2 ? 'Removed' : RESULT[code] ?? 'Unknown';
    const kb = String(h.kb || '');
    const row: UpdateHistoryRow = { kb, title: String(h.title), date: String(h.date || ''), result, ok: code === 2 || code === 3,
      kind: updateKind(h.title, pk[kb]), url: String(h.url || ''), times: 1 };
    const key = `${row.title}|${row.date}|${row.result}`;
    const prev = byKey.get(key);
    if (prev) prev.times += 1; else byKey.set(key, row);
  }
  return Array.from(byKey.values()).sort((a, b) => b.date.localeCompare(a.date));
}

/**
 * Every installed patch the asset reported: the full list (newer scans), the latest-8 list
 * (older scans) and the agent's bare KB list, one row per KB, newest first. With Windows'
 * update history (`uh`) each KB also gets Windows' own name, its kind and any failed attempts.
 */
export function windowsPatchRows(wu: any, agentKbs?: unknown, uh?: any): WindowsPatchRow[] {
  const byId = new Map<string, WindowsPatchRow>();
  const add = (h: any) => {
    const id = String((h && typeof h === 'object' ? h.id : h) ?? '').trim();
    if (!id) return;
    const prev = byId.get(id);
    const obj = h && typeof h === 'object' ? h : {};
    byId.set(id, { id, type: String(obj.type || prev?.type || ''), installed: patchDate(obj.installed) || prev?.installed || '', name: '', kind: '', failed: 0 });
  };
  for (const listed of [wu?.installed_hotfixes, wu?.recent_hotfixes]) if (Array.isArray(listed)) listed.forEach(add);
  if (Array.isArray(agentKbs)) agentKbs.forEach((kb) => { if (!byId.has(String(kb).trim())) add(kb); });
  const hist = Array.isArray(uh?.history) ? uh.history : [];
  const pk = uh?.packages && typeof uh.packages === 'object' ? uh.packages : {};
  for (const r of Array.from(byId.values())) {
    const mine = hist.filter((h: any) => String(h?.kb || '').toUpperCase() === r.id.toUpperCase() && h?.title);
    const named = mine.find((h: any) => Number(h.result) === 2) ?? mine[0];
    r.name = named ? String(named.title) : '';
    r.kind = updateKind(r.name, pk[r.id]);
    r.failed = mine.filter((h: any) => Number(h.result) === 4).length;
  }
  return Array.from(byId.values()).sort((a, b) => b.installed.localeCompare(a.installed) || a.id.localeCompare(b.id));
}

/** True when the rows are the whole list, not only the latest few an older scan kept. */
export const isFullPatchList = (wu: any, rows: WindowsPatchRow[]) =>
  Array.isArray(wu?.installed_hotfixes) || (typeof wu?.hotfix_count === 'number' && rows.length >= wu.hotfix_count);

/** The pending security updates a Linux scan named (apt: versions; dnf/yum: advisory + severity). */
export function linuxPendingRows(su: any): LinuxPendingRow[] {
  if (!Array.isArray(su?.pending_packages)) return [];
  return su.pending_packages
    .filter((p: any) => p && p.name)
    .map((p: any) => ({ name: String(p.name), installed: String(p.installed || ''), available: String(p.available || ''),
      from: String(p.advisory || p.source || ''), severity: String(p.severity || '') }));
}
