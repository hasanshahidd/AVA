'use client';

import { useCallback } from 'react';
import { useUrlState } from '@/lib/interactive/nav';

/**
 * Tab state kept in the URL query (`?tab=`), so it survives leaving the page and coming back, a reload and
 * a shared link. Drop-in replacement for `const [tab, setTab] = useState<T>(def)`.
 *
 * It follows the URL (not a copy read once on mount), and a tab switch is a history entry: browser Back
 * steps back through the tabs the user visited, then leaves the page. `valid` guards against a stale or
 * hand-edited `?tab=` selecting a tab that does not exist. The navigation model: docs/interactive/NAVIGATION.md
 */
export function useTabParam<T extends string>(
  defaultTab: T,
  valid: readonly T[],
  key: string = 'tab',
): [T, (t: T) => void] {
  const [tab, set] = useUrlState<T>(key, defaultTab, valid);
  const select = useCallback((t: T) => set(t), [set]);
  return [tab, select];
}
