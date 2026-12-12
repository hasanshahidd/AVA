/** Connector auto-sync timers: the choices the backend accepts (connectors/auto_sync.py CHOICES; 0 = Off). */
export const AUTO_SYNC_CHOICES = [5, 15, 30, 60, 240, 720, 1440, 0];

export function intervalLabel(minutes: number | null | undefined): string {
  if (minutes == null) return '';
  if (minutes === 0) return 'Off';
  return minutes < 60 ? `${minutes} min` : `${minutes / 60} h`;
}

/** The backend sends naive UTC timestamps; show them as local clock time (with the date when not today). */
export function clockTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(/(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`);
  if (isNaN(d.getTime())) return '—';
  const t = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return d.toDateString() === new Date().toDateString() ? t : `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })} ${t}`;
}
