'use client';

// The workspace time zone scheduled reports run in (GET/PUT /report-schedules/time-zone).
// Everyone sees it; only an administrator can change it. Default Asia/Karachi.
import React, { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Globe2, Loader2 } from 'lucide-react';
import { useToast } from '@/components/ui';
import { apiErrorMessage, reportSchedulesApi } from '@/lib/reportingExtrasApi';
import { btnRow, inputCls } from './shared';

/** The workspace time zone report cells are shown in (undefined until loaded: the viewer's zone). */
export function useWorkspaceTimeZone(): string | undefined {
  const { data } = useQuery({ queryKey: ['report-time-zone'], queryFn: async () => (await reportSchedulesApi.timeZone()).data, staleTime: 5 * 60_000 });
  return data?.time_zone;
}

function zoneList(current: string): string[] {
  let all: string[] = [];
  try {
    all = Intl.supportedValuesOf('timeZone');
  } catch {
    /* older browser: offer the current zone and the default only */
  }
  return Array.from(new Set([current, 'Asia/Karachi', 'UTC', ...all]));
}

export default function TimeZoneSetting() {
  const qc = useQueryClient();
  const { toast } = useToast();
  const { data } = useQuery({ queryKey: ['report-time-zone'], queryFn: async () => (await reportSchedulesApi.timeZone()).data });
  const [editing, setEditing] = useState(false);
  const [pick, setPick] = useState('');
  const [saving, setSaving] = useState(false);
  if (!data) return null;

  const save = async () => {
    setSaving(true);
    try {
      await reportSchedulesApi.setTimeZone(pick);
      qc.invalidateQueries({ queryKey: ['report-time-zone'] });
      qc.invalidateQueries({ queryKey: ['report-schedules'] });
      toast({ title: 'Time zone saved', message: `Scheduled reports now run in ${pick}.`, type: 'success' });
      setEditing(false);
    } catch (e) {
      toast({ title: 'Could not save the time zone', message: apiErrorMessage(e), type: 'error' });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mt-4 flex flex-wrap items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-subtle)] px-3 py-2 text-[13px] text-[var(--color-text)]">
      <Globe2 size={15} className="flex-none" style={{ color: 'var(--color-base)' }} />
      {editing ? (
        <>
          <select aria-label="Workspace time zone" value={pick} onChange={(e) => setPick(e.target.value)} className={`${inputCls} !w-auto`}>
            {zoneList(data.time_zone).map((z) => <option key={z} value={z}>{z}</option>)}
          </select>
          <button onClick={save} disabled={saving || !pick} className={btnRow}>
            {saving && <Loader2 size={13} className="animate-spin" />} Save
          </button>
          <button onClick={() => setEditing(false)} className={btnRow}>Cancel</button>
        </>
      ) : (
        <>
          <span>
            Send times are in <b>{data.time_zone}</b>
            {data.time_zone === data.default ? ' (the default)' : ''}: a schedule set for 08:00 goes out at 08:00 there,
            whatever time zone your browser is in.
          </span>
          {data.can_edit && (
            <button onClick={() => { setPick(data.time_zone); setEditing(true); }} className={btnRow}>Change</button>
          )}
        </>
      )}
    </div>
  );
}
