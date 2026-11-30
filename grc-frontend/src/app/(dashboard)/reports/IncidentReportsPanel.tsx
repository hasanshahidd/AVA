'use client';

// Reports → Incident reports (SBP) (rd-rca-kb, owner decision C: reporting belongs in Reports, not in each ticket).
// The list of every ticket's incident report, "New incident report" with a picker of the incidents one may be written
// for (major, P1/P2, or with a root cause analysis), and the report workspace itself: the same generate / complete /
// second-manager approval / print-PDF-Word flow as before (helpdesk/tickets/[name]/_rca_incident_report.tsx over the
// unchanged /helpdesk/tickets/{name}/rca/report/* API). State is in the URL: ?tab=incident&ticket=<name> opens a
// ticket's report (the ticket page's "Incident report" action links here), &pick=1 the picker, so Back is exact.
import React, { useEffect, useState } from 'react';
import Link from 'next/link';
import { ArrowLeft, ExternalLink, FileText, Plus, Search } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import { useQueryParam } from '@/lib/useQueryParam';
import { HowThisWorks } from '../helpdesk/_how';
import { Modal } from '../helpdesk/_admin';
import { useHd } from '../helpdesk/_ui';
import { IncidentReport } from '../helpdesk/tickets/[name]/_rca_incident_report';
import { useRcaZone } from '../helpdesk/tickets/[name]/_rca_parts';
import { useWorkspaceTimeZone } from './TimeZoneSetting';
import { ACCENT, Chip, EmptyBlock, PanelShell, btnGhost, btnPrimary, fmtWhen, inputCls } from './shared';

type TicketRef = { name: string; subject?: string | null; process?: string; is_major?: boolean; priority?: string | null; status?: string | null };
type Row = {
  ticket: TicketRef; version: number; versions: number; template: string; template_name?: string | null;
  stage: string; status: string; author: string; approved_by?: string | null; updated?: string | null;
};
type Eligible = TicketRef & { why: string; has_report: boolean };

const STATUS: Record<string, [string, 'muted' | 'warn' | 'ok']> = {
  draft: ['Draft', 'muted'], in_review: ['In review', 'warn'], approved: ['Approved', 'ok'],
};
const STAGE: Record<string, string> = { initial: 'Initial', final: 'Final' };
const SEARCH_DELAY_MS = 250;

function Picker({ onPick, onClose }: { onPick: (name: string) => void; onClose: () => void }) {
  const [q, setQ] = useState('');
  const [term, setTerm] = useState('');
  useEffect(() => { const t = setTimeout(() => setTerm(q.trim()), SEARCH_DELAY_MS); return () => clearTimeout(t); }, [q]);
  const { data, loading, error } = useHd<{ items: Eligible[] }>(`/helpdesk/incident-reports/eligible?q=${encodeURIComponent(term)}`);
  const items = data?.items || [];
  return (
    <Modal open onClose={onClose} title="New incident report"
      subtitle="Pick the incident: a major, P1 or P2 incident, or one with a root cause analysis (its own or its problem's).">
      <div className="relative mb-3">
        <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]" />
        <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by subject or ticket number"
          aria-label="Search incidents" className={`${inputCls} pl-8`} />
      </div>
      {error ? <p className="text-sm text-[var(--color-danger)]">{error}</p>
        : loading && !data ? <p className="text-sm text-[var(--color-muted)]">Loading incidents…</p>
          : items.length === 0 ? (
            <p className="rounded-lg border border-dashed border-[var(--color-border)] px-3 py-6 text-center text-sm text-[var(--color-muted)]">
              {term ? 'No matching incident is major, P1/P2 or has a root cause analysis.' : 'No incident is major, P1/P2 or has a root cause analysis yet.'}
            </p>
          ) : (
            <ul className="flex max-h-[50vh] flex-col gap-1.5 overflow-y-auto">
              {items.map((t) => (
                <li key={t.name}>
                  <button type="button" onClick={() => onPick(t.name)}
                    className="flex w-full items-start justify-between gap-3 rounded-lg border border-[var(--color-border)] px-3 py-2 text-left hover:bg-[var(--color-subtle)]">
                    <span className="min-w-0">
                      <span className="block text-sm font-medium text-[var(--color-text)]" title={t.subject || undefined}>#{t.name} {t.subject || 'Untitled incident'}</span>
                      <span className="block text-xs text-[var(--color-muted)]">{[t.why, t.status].filter(Boolean).join(' · ')}</span>
                    </span>
                    {t.has_report && <Chip tone="info">Has a report</Chip>}
                  </button>
                </li>
              ))}
            </ul>
          )}
    </Modal>
  );
}

function Workspace({ name, onBack }: { name: string; onBack: () => void }) {
  useRcaZone();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission('helpdesk:tickets:edit');
  const { data } = useHd<any>(`/helpdesk/tickets/${encodeURIComponent(name)}`);
  const t = data?.ticket;
  return (
    <section className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-sm">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <button type="button" onClick={onBack} className="mb-1 inline-flex items-center gap-1 text-xs text-[var(--color-muted)] hover:text-[var(--color-text)]">
            <ArrowLeft size={13} /> All incident reports
          </button>
          <h2 className="text-[15px] font-semibold text-[var(--color-text)]" title={t?.subject || undefined}>
            Incident report · #{name}{t?.subject ? ` ${t.subject}` : ''}
          </h2>
        </div>
        <Link href={`/helpdesk/tickets/${encodeURIComponent(name)}`} className={btnGhost}><ExternalLink size={14} /> Open ticket</Link>
      </div>
      <IncidentReport name={name} canEdit={canEdit} canDecide={canEdit && hasPermission('helpdesk:processes:manage')} />
    </section>
  );
}

export default function IncidentReportsPanel() {
  const [ticket, setTicket] = useQueryParam<string>('ticket', '');
  const [pick, setPick] = useQueryParam<string>('pick', '');
  const tz = useWorkspaceTimeZone();
  const { data, loading, error } = useHd<{ items: Row[]; total: number }>('/helpdesk/incident-reports');
  if (ticket) return <Workspace name={ticket} onBack={() => setTicket(null)} />;
  const items = data?.items || [];
  const open = (name: string) => {
    // the picker's history entry is replaced by the report's, so Back from the report returns to the list
    const { pathname, search } = window.location;
    const params = new URLSearchParams(search);
    params.delete('pick');
    params.set('ticket', name);
    window.history.replaceState(null, '', `${pathname}?${params.toString()}`);
  };
  return (
    <PanelShell icon={FileText} title="Incident reports (SBP)"
      description="Reports on incidents for management or the regulator: generated from the ticket's facts and root cause analysis, completed, approved by a second manager, then printed or exported."
      actions={<button type="button" onClick={() => setPick('1')} className={btnPrimary} style={{ background: ACCENT }}><Plus size={15} /> New incident report</button>}>
      <div className="mt-4">
        <HowThisWorks id="reports-incident-reports">
          Pick an incident (major, P1/P2, or one with a root cause analysis, its own or its problem&apos;s), choose the template
          and stage, then <b>Draft with AI</b>: the AI writes each section from the ticket&apos;s facts with secrets, card numbers
          and email addresses masked first. Edit or accept each section, submit it, and a second manager approves it; an
          approved version can no longer change. Export it as a printable page (Save as PDF) or a Word file.
        </HowThisWorks>
      </div>
      {error ? <p className="mt-4 text-sm text-[var(--color-danger)]">{error}</p>
        : loading && !data ? <p className="mt-4 text-sm text-[var(--color-muted)]">Loading incident reports…</p>
          : items.length === 0 ? (
            <EmptyBlock icon={FileText} title="No incident reports yet">
              Start one with <b>New incident report</b>: it lists the incidents a report can be written for.
            </EmptyBlock>
          ) : (
            <div className="mt-4 overflow-x-auto rounded-lg border border-[var(--color-border)]">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-[var(--color-subtle)] text-left text-xs font-semibold uppercase tracking-wide text-[var(--color-muted)]">
                  <tr>
                    <th className="px-3 py-2">Ticket</th><th className="px-3 py-2">Template</th><th className="px-3 py-2">Stage</th>
                    <th className="px-3 py-2">Status</th><th className="px-3 py-2">Author</th><th className="px-3 py-2">Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((r) => {
                    const [label, tone] = STATUS[r.status] ?? [r.status, 'muted'];
                    return (
                      <tr key={r.ticket.name} onClick={() => setTicket(r.ticket.name)} title="Open this incident report"
                        className="cursor-pointer border-t border-[var(--color-border)] hover:bg-[var(--color-subtle)]">
                        <td className="px-3 py-2">
                          <span className="block font-medium text-[var(--color-text)]" title={r.ticket.subject || undefined}>#{r.ticket.name} {r.ticket.subject}</span>
                          <span className="block text-xs text-[var(--color-muted)]">{[r.ticket.is_major ? 'Major incident' : r.ticket.priority, r.ticket.status].filter(Boolean).join(' · ')}</span>
                        </td>
                        <td className="px-3 py-2">{r.template_name || r.template}</td>
                        <td className="px-3 py-2">{STAGE[r.stage] || r.stage}{r.versions > 1 ? ` · version ${r.version}` : ''}</td>
                        <td className="px-3 py-2"><Chip tone={tone} title={r.approved_by ? `Approved by ${r.approved_by}` : undefined}>{label}</Chip></td>
                        <td className="px-3 py-2">{r.author}</td>
                        <td className="px-3 py-2 whitespace-nowrap">{fmtWhen(r.updated, tz)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
      {pick === '1' && <Picker onPick={open} onClose={() => setPick(null)} />}
    </PanelShell>
  );
}
