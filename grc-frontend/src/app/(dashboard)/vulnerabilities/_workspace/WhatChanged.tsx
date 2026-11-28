'use client';

/**
 * "Why did this number change?" for the open-findings number on the Vulnerabilities overview.
 *
 * A panel with the two movements behind the backlog over a chosen window (7 / 30 / 90 days), under the page
 * cross-filter: what ENTERED (distinct findings first detected in the window, any state) and what LEFT
 * (records resolved in the window) — each as a dated list. The two counts come from /vulnerabilities/flow and
 * are the totals of the lists below them (same endpoint family, same filters); each count is also a <Drill>
 * into the full drawer. Rows open the finding.
 */
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import Link from 'next/link';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { X } from 'lucide-react';
import { Drill } from '@/components/interactive';
import { findingsFlow, listFindings, type FindingRow } from '@/lib/interactive/api';
import type { Filters } from '@/lib/interactive/filters';
import { SEV, sevOf, utc } from '@/lib/interactive/tokens';

const WINDOWS = [7, 30, 90];
const LIST_LIMIT = 50;   // the panel shows the latest 50 of each; the count above each list drills into all of them
const day = (iso?: string | null) => { const d = utc(iso); return d ? d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : '—'; };

export default function WhatChanged({ pageFilters, onClose }: { pageFilters: Filters; onClose: () => void }) {
  const [days, setDays] = useState(7);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('[data-drill-drawer]')) onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const flow = useQuery({ queryKey: ['idash', 'what-changed', 'flow', pageFilters, days], queryFn: () => findingsFlow(pageFilters, days), placeholderData: keepPreviousData, retry: 1 });
  const span = flow.data ? `${flow.data.start_at.slice(0, 10)}..${flow.data.end_at.slice(0, 10)}` : '';
  const entered: Filters = { ...pageFilters, first: span, state: 'all' };
  const left: Filters = { ...pageFilters, resolved: span, state: 'all', raw: '1' };
  const list = (key: string, f: Filters) => ({
    queryKey: ['idash', 'what-changed', key, f], enabled: !!span, placeholderData: keepPreviousData, retry: 1,
    queryFn: () => listFindings(f, { skip: 0, limit: LIST_LIMIT, sort: '-discovered_at' }),
  });
  const inQ = useQuery(list('entered', entered));
  const outQ = useQuery(list('left', left));
  if (typeof document === 'undefined') return null;

  const column = (title: string, sub: string, tone: string, n: number | undefined, f: Filters, q: typeof inQ, dateOf: (r: FindingRow) => string, kind: string) => (
    <section data-what-changed={kind} style={{ flex: '1 1 0', minWidth: 0, display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%' }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, padding: '0 2px 8px' }}>
        <b style={{ fontSize: 22, fontWeight: 700, color: tone, fontVariantNumeric: 'tabular-nums' }}>
          {n == null ? '…' : <Drill as="span" variant="text" scope="none" entity="findings" filters={f} count={n} label={`${title}: ${sub}`}>{n.toLocaleString()}</Drill>}
        </b>
        <span style={{ fontSize: 13, fontWeight: 600, color: '#0F172A' }}>{title}</span>
        <span style={{ fontSize: 11, color: '#64748B' }}>{sub}</span>
      </div>
      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', border: '1px solid #E2E5EC', borderRadius: 10 }}>
        {q.isLoading || !span ? <p style={{ margin: 0, padding: 14, fontSize: 12, color: '#64748B' }}>Loading…</p>
          : q.isError ? <p style={{ margin: 0, padding: 14, fontSize: 12, color: '#B23A3A' }}>Could not load this list. <button type="button" onClick={() => q.refetch()} style={{ all: 'unset', cursor: 'pointer', color: '#005B96', fontWeight: 600 }}>Retry</button></p>
            : !q.data?.rows.length ? <p data-what-changed-empty style={{ margin: 0, padding: 14, fontSize: 12, color: '#64748B' }}>Nothing {kind === 'entered' ? 'entered' : 'left'} the backlog in this window.</p>
              : q.data.rows.map((r) => {
                const t = SEV[sevOf(r.severity)];
                return (
                  <Link key={r.id} href={`/vulnerabilities/${r.id}`} data-what-changed-row style={{ display: 'flex', alignItems: 'center', gap: 9, padding: '7px 10px', borderBottom: '1px solid #F0F3F5', textDecoration: 'none', color: '#0F172A', fontSize: 12 }}>
                    <span title={t.label} style={{ width: 8, height: 8, borderRadius: 2, background: t.c, flex: 'none' }} />
                    <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={r.title}>{r.title}</span>
                    <span style={{ flex: 'none', fontSize: 11, color: '#64748B', fontVariantNumeric: 'tabular-nums' }}>{dateOf(r)}</span>
                  </Link>
                );
              })}
      </div>
      {q.data && q.data.total > q.data.rows.length && <p style={{ margin: '6px 2px 0', fontSize: 11, color: '#64748B' }}>Latest {q.data.rows.length} of {q.data.total.toLocaleString()} — click the number for all of them.</p>}
    </section>
  );

  return createPortal(
    <div role="presentation" onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 55 /* under the Drill Drawer (60): a count clicked here opens the drawer on top */, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16, background: 'rgba(15,23,42,.35)' }}>
      <div role="dialog" aria-modal="true" aria-label="What changed in the open backlog" data-what-changed-panel onClick={(e) => e.stopPropagation()}
        style={{ width: 'min(920px, 100%)', height: 'min(560px, 88vh)', display: 'flex', flexDirection: 'column', background: '#fff', borderRadius: 14, border: '1px solid #E2E5EC', borderTop: '3px solid #005B96', boxShadow: '0 24px 64px rgba(15,23,42,.3)', padding: 16, fontFamily: 'inherit' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12 }}>
          <b style={{ fontSize: 15, color: '#0F172A' }}>What changed in the open backlog</b>
          <span role="group" aria-label="Window" style={{ display: 'inline-flex', border: '1px solid #E2E5EC', borderRadius: 8, overflow: 'hidden' }}>
            {WINDOWS.map((d) => (
              <button key={d} type="button" data-window={d} aria-pressed={days === d} onClick={() => setDays(d)}
                style={{ all: 'unset', cursor: 'pointer', padding: '4px 11px', fontSize: 12, fontWeight: 600, background: days === d ? '#005B96' : '#fff', color: days === d ? '#fff' : '#334155' }}>{d} days</button>
            ))}
          </span>
          {flow.data && <span style={{ fontSize: 11.5, color: '#64748B' }}>{day(flow.data.start_at)} – {day(flow.data.end_at)}{flow.data.mttr_days != null ? ` · mean time to fix ${Math.round(flow.data.mttr_days)}d` : ''}</span>}
          <button type="button" onClick={onClose} aria-label="Close" style={{ all: 'unset', cursor: 'pointer', marginLeft: 'auto', display: 'grid', placeItems: 'center', width: 28, height: 28, borderRadius: 8, border: '1px solid #E2E5EC', color: '#334155' }}><X size={15} /></button>
        </div>
        <div style={{ display: 'flex', gap: 16, flex: 1, minHeight: 0, overflow: 'hidden' }}>
          {column('Entered', 'first detected in the window', '#C0682F', flow.data?.added, entered, inQ, (r) => day(r.discovered_at), 'entered')}
          {column('Left', 'resolved in the window', '#1F7A54', flow.data?.resolved, left, outQ, (r) => day((r as FindingRow & { resolved_at?: string | null }).resolved_at), 'left')}
        </div>
      </div>
    </div>,
    document.body,
  );
}
