// Inactivity shared across tabs: every tab shares one login token, so a tab may sign out only when the
// most recent activity in ANY tab is older than the idle window. Pure helpers + localStorage keys.
// Checked by scripts/idleShared.selfcheck.mjs.

export const LAST_ACTIVITY_KEY = "grc:lastActivity";
export const IDLE_LOGOUT_KEY = "grc:idleLogoutAt";

/** The newest activity time we know of: this tab's or the shared one (a bad stored value is ignored). */
export function latestActivity(local: number, shared: string | null): number {
  const s = Number(shared);
  return Number.isFinite(s) && s > local ? s : local;
}

/** ms until the idle window ends, counted from the newest activity in any tab (never negative). */
export function idleMsLeft(lastAny: number, now: number, idleMs: number): number {
  return Math.max(0, idleMs - (now - lastAny));
}

export function readShared(key: string): string | null {
  try { return localStorage.getItem(key); } catch { return null; }
}

export function writeShared(key: string, value: string): void {
  try { localStorage.setItem(key, value); } catch { /* storage blocked: this tab still works alone */ }
}
