'use client';

// Reports — the dedicated area for building, saving, scheduling and downloading the
// product's reports. Four tabs:
//   Report builder  the custom Report Builder (incl. the SBP regulatory return as
//                   a dataset; kept mounted so its state survives tab switches)
//   Saved reports   saved definitions (/reporting/reports) + ready-made audit exports
//   Scheduled       emailed reports on a schedule (/report-schedules)
//   Trends          metric history, change and status vs target (/reporting/trends/*)
//   Incident reports  Help Desk incident reports (SBP), moved here from the ticket page (IncidentReportsPanel)
//   Help Desk library  41 ready-made Help Desk reports with parameters, charts and drill-down (HdLibraryPanel)
//   Help Desk custom reports  the no-code report builder (HdBuilder) and read-only SQL (ScriptReportsPanel)
// The page title lives in the top bar (Header PAGE_TITLES '/reports'), so the
// body renders only the tab bar and the cards — no second heading.
import React, { useCallback, useRef, useState } from 'react';
import { Table2, Bookmark, CalendarClock, Activity, Code2, FileText, Library, type LucideIcon } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import { useTabParam } from '@/lib/useTabParam';
import type {
  BuilderLoadRequest, BuilderSnapshot, SavedReport,
} from '@/lib/reportingExtrasApi';
import ReportBuilderCard from './ReportBuilderCard';
import BuilderActions from './BuilderActions';
import SaveReportDialog from './SaveReportDialog';
import SavedReportsPanel from './SavedReportsPanel';
import ScheduledReportsPanel from './ScheduledReportsPanel';
import ScheduleModal, { type ScheduleEditor } from './ScheduleModal';
import TrendsPanel from './TrendsPanel';
import ScriptReportsPanel from './ScriptReportsPanel';
import IncidentReportsPanel from './IncidentReportsPanel';
import HdLibraryPanel from './HdLibraryPanel';

const TAB_IDS = ['builder', 'saved', 'scheduled', 'trends', 'library', 'script', 'incident'] as const;
type TabId = (typeof TAB_IDS)[number];
const TABS: { id: TabId; label: string; icon: LucideIcon }[] = [
  { id: 'builder', label: 'Report builder', icon: Table2 },
  { id: 'saved', label: 'Saved reports', icon: Bookmark },
  { id: 'scheduled', label: 'Scheduled', icon: CalendarClock },
  { id: 'trends', label: 'Trends', icon: Activity },
  { id: 'library', label: 'Help Desk library', icon: Library }, // r18: ready-made Help Desk reports (hd_std_*)
  { id: 'script', label: 'Help Desk custom reports', icon: Code2 }, // r18 no-code builder + read-only SQL reports
  { id: 'incident', label: 'Incident reports (SBP)', icon: FileText }, // Help Desk incident reports (rd-rca-kb)
];

export default function ReportsPage() {
  const [tab, setTab] = useTabParam<TabId>('builder', TAB_IDS);
  const { hasAnyPermission, hasPermission } = usePermissions();
  const canScript = hasAnyPermission(['helpdesk:reports:view', 'helpdesk:reports:script']);
  // the incident report holds ticket data: Reports access and ticket view, as the API (incident_reports.py)
  const canIncident = hasPermission('helpdesk:reports:view') && hasPermission('helpdesk:tickets:view');

  // What the Report Builder holds right now (reported by the card) — powers Save / Schedule.
  const [snapshot, setSnapshot] = useState<BuilderSnapshot | null>(null);
  // A definition to push into the builder ("Open" on a saved report).
  const [loadReq, setLoadReq] = useState<BuilderLoadRequest | null>(null);
  // The saved report the builder was last opened from / saved as (so Save can update it).
  const [loadedFrom, setLoadedFrom] = useState<SavedReport | null>(null);
  const [saveOpen, setSaveOpen] = useState(false);
  const [scheduleEditor, setScheduleEditor] = useState<ScheduleEditor | null>(null);
  const nonce = useRef(0);

  const openInBuilder = useCallback(
    (r: SavedReport) => {
      const spec = r.spec ?? {};
      nonce.current += 1;
      setLoadReq({
        nonce: nonce.current,
        snapshot: {
          dataset: r.dataset,
          columns: spec.columns ?? [],
          filters: spec.filters ?? [],
          logic: spec.logic === 'OR' ? 'OR' : 'AND',
          format: spec.format ?? 'xlsx',
          assetIds: Array.isArray(spec.asset_ids) ? spec.asset_ids : [],
          assetCategories: Array.isArray(spec.asset_categories) ? spec.asset_categories : [],
        },
      });
      setLoadedFrom(r);
      setTab('builder');
    },
    [setTab],
  );

  return (
    <div className="space-y-4">
      <div role="tablist" aria-label="Reports" className="flex flex-wrap gap-1 border-b border-[var(--color-border)]">
        {TABS.filter((t) => ((t.id !== 'script' && t.id !== 'library') || canScript) && (t.id !== 'incident' || canIncident)).map((t) => {
          const active = tab === t.id;
          return (
            <button
              key={t.id}
              role="tab"
              aria-selected={active}
              onClick={() => setTab(t.id)}
              className="-mb-px inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2.5 text-sm font-medium transition-colors"
              style={
                active
                  ? { borderColor: 'var(--color-base)', color: 'var(--color-base)' }
                  : { borderColor: 'transparent', color: 'var(--color-muted)' }
              }
            >
              <t.icon size={15} /> {t.label}
            </button>
          );
        })}
      </div>

      {/* Kept mounted (just hidden) so the builder's columns / filters survive a trip to another tab. */}
      <div className={tab === 'builder' ? 'space-y-4' : 'hidden'}>
        <ReportBuilderCard
          load={loadReq}
          onSnapshot={setSnapshot}
          footerExtras={
            <BuilderActions
              snapshot={snapshot}
              onSave={() => setSaveOpen(true)}
              onSchedule={() => snapshot && setScheduleEditor({ mode: 'new', source: { kind: 'inline', snapshot } })}
            />
          }
        />
      </div>

      {tab === 'saved' && (
        <SavedReportsPanel
          onLoad={openInBuilder}
          onSchedule={(r) => setScheduleEditor({ mode: 'new', source: { kind: 'saved', slug: r.slug, name: r.name } })}
          onGoBuilder={() => setTab('builder')}
          onScheduleDataset={(snap) => setScheduleEditor({ mode: 'new', source: { kind: 'inline', snapshot: snap } })}
          onDeleted={(r) =>
            setLoadedFrom((cur) => (cur && cur.slug === r.slug && cur.is_mine === r.is_mine ? null : cur))
          }
        />
      )}
      {tab === 'scheduled' && (
        <ScheduledReportsPanel
          onNew={() => setScheduleEditor({ mode: 'new' })}
          onEdit={(s) => setScheduleEditor({ mode: 'edit', schedule: s })}
        />
      )}
      {tab === 'trends' && <TrendsPanel />}
      {tab === 'incident' && canIncident && <IncidentReportsPanel />}
      {tab === 'library' && canScript && (
        <HdLibraryPanel onSchedule={(snap) => setScheduleEditor({ mode: 'new', source: { kind: 'inline', snapshot: snap } })} />
      )}
      {tab === 'script' && canScript && (
        <ScriptReportsPanel onSchedule={(r) => setScheduleEditor({ mode: 'new', source: { kind: 'script', id: r.id, name: r.name } })} />
      )}

      <SaveReportDialog
        open={saveOpen}
        onClose={() => setSaveOpen(false)}
        snapshot={snapshot}
        loadedFrom={loadedFrom}
        onSaved={setLoadedFrom}
      />
      <ScheduleModal editor={scheduleEditor} onClose={() => setScheduleEditor(null)} />
    </div>
  );
}
