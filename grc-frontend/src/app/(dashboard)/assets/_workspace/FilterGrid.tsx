'use client';

/**
 * The register's quick filters (type, criticality, status, scan) as labelled rows at the top of the search bar's one
 * Filters panel (owner 2026-12-07). The dropdowns are the same FilterSelects that sat in the row before.
 */
import type { ReactNode } from 'react';

export function FilterGrid({ active, onClear, children }: { active: boolean; onClear: () => void; children: ReactNode }) {
  return (
    <div data-register-quick-filters>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
        <span style={{ fontSize: 10.5, fontWeight: 700, letterSpacing: '.05em', textTransform: 'uppercase', color: '#8a95a1' }}>Quick filters</span>
        {active && (
          <button type="button" onClick={onClear} style={{ border: 'none', background: 'transparent', color: '#005B96', fontWeight: 600, fontSize: 11.5, cursor: 'pointer' }}>
            Clear
          </button>
        )}
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: '6px 12px', alignItems: 'center' }}>{children}</div>
    </div>
  );
}

/** A labelled row of the grid. */
export function FilterField({ label, children }: { label: string; children: ReactNode }) {
  return <><span style={{ fontSize: 11.5, fontWeight: 600, color: '#6B7787' }}>{label}</span><div>{children}</div></>;
}
