/**
 * How much of a CIS benchmark has actually been assessed on an asset.
 *
 * The CIS score stays passed / (passed + failed). This only says how far that score can be trusted:
 * when fewer than 10% of the asset's rules have a pass/fail verdict the score is PROVISIONAL, and every
 * surface shows it muted with the coverage beside it, never as a green or "excellent" badge.
 */
export const CIS_MIN_ASSESSED_SHARE = 0.1;

export function cisCoverage(assessed: number, rules: number) {
  const a = Math.max(0, assessed || 0);
  const r = Math.max(0, rules || 0);
  const low = a > 0 && r > 0 && a / r < CIS_MIN_ASSESSED_SHARE;
  return {
    low,
    /** "2 of 562 rules assessed" (just "2 rules assessed" when the rule total is unknown) */
    text: r > 0 ? `${a.toLocaleString()} of ${r.toLocaleString()} rules assessed` : `${a.toLocaleString()} rules assessed`,
    note: low ? 'Provisional score: fewer than 10% of the CIS rules of this asset have been assessed.' : '',
  };
}
