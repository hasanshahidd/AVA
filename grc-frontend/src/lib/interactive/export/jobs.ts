/**
 * Export jobs — the honest states of every download / print: progress, Cancel, "why it failed" + Retry,
 * and a short confirmation. A tiny external store (no provider needed): <ExportToasts> shows it.
 *
 *   runJob('Findings by severity — Excel', async (ctl) => { ctl.progress(120, 1124); ... return 'Saved 1,124 rows'; });
 */
export type Job = {
  id: number; label: string;
  state: 'running' | 'done' | 'error' | 'cancelled';
  done?: number; total?: number; note?: string;
  message?: string;
  cancel?: () => void; retry?: () => void;
};
export type JobCtl = {
  signal: AbortSignal;
  /** Rows (or pages) finished so far; `note` replaces the default wording. */
  progress: (done: number, total?: number, note?: string) => void;
  /** Throws if the user pressed Cancel. Call between steps of long work. */
  check: () => void;
};
export class Cancelled extends Error { constructor() { super('Cancelled'); this.name = 'Cancelled'; } }

let jobs: Job[] = [];
let seq = 0;
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());
const patch = (id: number, p: Partial<Job>) => { jobs = jobs.map((j) => (j.id === id ? { ...j, ...p } : j)); emit(); };

export const jobStore = {
  subscribe: (f: () => void) => { subs.add(f); return () => { subs.delete(f); }; },
  get: () => jobs,
  dismiss: (id: number) => { jobs = jobs.filter((j) => j.id !== id); emit(); },
};

/** Plain words for the usual failures, so the toast says why. */
export function reason(e: unknown): string {
  const any = e as { response?: { status?: number }; message?: string; name?: string };
  const s = any?.response?.status;
  if (s === 401 || s === 403) return 'You are not allowed to read these records.';
  if (s === 429) return 'The service is busy (rate limited). Wait a moment and retry.';
  if (s && s >= 500) return 'The service returned an error while reading the records.';
  if (any?.message === 'Network Error') return 'The connection dropped while reading the records.';
  if (any?.name === 'NotAllowedError') return 'The browser blocked this (the page must be focused, and clipboard access allowed).';
  return any?.message || 'Something went wrong.';
}

export function runJob(label: string, work: (ctl: JobCtl) => Promise<string | void>): Promise<void> {
  const id = ++seq;
  const ac = new AbortController();
  const check = () => { if (ac.signal.aborted) throw new Cancelled(); };
  jobs = [...jobs.filter((j) => j.state === 'running' || j.state === 'error'), { id, label, state: 'running', cancel: () => ac.abort() }];
  emit();
  return work({ signal: ac.signal, check, progress: (done, total, note) => { check(); patch(id, { done, total, note }); } })
    .then((message) => {
      if (ac.signal.aborted) throw new Cancelled();
      patch(id, { state: 'done', message: message || 'Done', cancel: undefined });
      window.setTimeout(() => jobStore.dismiss(id), 5000);
    })
    .catch((e) => {
      if (e instanceof Cancelled || ac.signal.aborted) {
        patch(id, { state: 'cancelled', message: 'Cancelled — nothing was saved', cancel: undefined });
        window.setTimeout(() => jobStore.dismiss(id), 3500);
      } else {
        patch(id, { state: 'error', message: reason(e), cancel: undefined, retry: () => { jobStore.dismiss(id); void runJob(label, work); } });
      }
    });
}
