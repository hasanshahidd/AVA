"use client";

// Site › building › floor picker (wave-e). Reads GET /helpdesk/locations (agents,
// settings admins and requesters can all read it). Private file: not a route.
import Link from "next/link";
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
  if (!loading && !locations.length) {  // deploy 4: say where to add them instead of a dead, disabled box
    return (
      <p className="m-0 py-1.5 text-[12.5px] text-slate-500">
        No locations yet. <Link href="/helpdesk/admin/locations" className="font-semibold text-[#005B96] hover:underline">Add them in Settings → Locations</Link>
      </p>
    );
  }
  return (
    <Select aria-label={ariaLabel} value={value} onChange={(e) => onChange(e.target.value)}
      disabled={disabled || loading}>
      <option value="">{loading ? "Loading…" : "— None —"}</option>
      {locations.map((l) => <option key={l.id} value={String(l.id)}>{l.path}</option>)}
    </Select>
  );
}
