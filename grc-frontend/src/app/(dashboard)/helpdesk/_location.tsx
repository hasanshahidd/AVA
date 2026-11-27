"use client";

// Site › building › floor picker (wave-e). Reads GET /helpdesk/locations (agents,
// settings admins and requesters can all read it). Private file: not a route.
import { useHd } from "./_ui";
import { Select } from "./_admin";

export type Loc = { id: number; name: string; level: string; parent_id: number | null; path: string };

export function useLocations() {
  const { data, loading } = useHd<{ locations: Loc[] }>("/helpdesk/locations");
  return { locations: data?.locations || [], loading };
}

/** value/onChange carry the location id as a string ("" = none). */
export function LocationSelect({ value, onChange, ariaLabel = "Location", disabled }: {
  value: string; onChange: (v: string) => void; ariaLabel?: string; disabled?: boolean;
}) {
  const { locations, loading } = useLocations();
  return (
    <Select aria-label={ariaLabel} value={value} onChange={(e) => onChange(e.target.value)}
      disabled={disabled || loading || !locations.length}>
      <option value="">{loading ? "Loading…" : locations.length ? "— None —" : "No locations set up"}</option>
      {locations.map((l) => <option key={l.id} value={String(l.id)}>{l.path}</option>)}
    </Select>
  );
}
