// Patch lists for an asset's Security telemetry: every installed Windows update and
// every pending Linux security update, as table rows.

export type WindowsPatchRow = { id: string; type: string; installed: string };
export type LinuxPendingRow = { name: string; installed: string; available: string; from: string; severity: string };

/** Windows' Get-HotFix date ("12/09/2026 00:00:00") as 2026-12-09; anything else as given. */
export const patchDate = (s: unknown) => String(s ?? '').replace(/^(\d\d)\/(\d\d)\/(\d{4}).*/, '$3-$1-$2').trim();

/** Microsoft Update Catalog search for one KB. */
export const catalogUrl = (kb: string) => `https://www.catalog.update.microsoft.com/Search.aspx?q=${encodeURIComponent(kb)}`;

/**
 * Every installed patch the asset reported: the full list (newer scans), the latest-8 list
 * (older scans) and the agent's bare KB list, one row per KB, newest first.
 */
export function windowsPatchRows(wu: any, agentKbs?: unknown): WindowsPatchRow[] {
  const byId = new Map<string, WindowsPatchRow>();
  const add = (h: any) => {
    const id = String((h && typeof h === 'object' ? h.id : h) ?? '').trim();
    if (!id) return;
    const prev = byId.get(id);
    const obj = h && typeof h === 'object' ? h : {};
    byId.set(id, { id, type: String(obj.type || prev?.type || ''), installed: patchDate(obj.installed) || prev?.installed || '' });
  };
  for (const listed of [wu?.installed_hotfixes, wu?.recent_hotfixes]) if (Array.isArray(listed)) listed.forEach(add);
  if (Array.isArray(agentKbs)) agentKbs.forEach((kb) => { if (!byId.has(String(kb).trim())) add(kb); });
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
