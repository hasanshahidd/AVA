'use client';

/** An edit form over settings that someone else may change meanwhile. It follows the server while it holds no
 *  unsaved change. With unsaved changes it keeps them, and when the server's values of the form's fields change it
 *  says so (StaleNotice): reload theirs, or keep mine and save over theirs on purpose. `base` is the version the
 *  form is based on, sent as base_version; a newer version that changed none of the form's fields is taken silently. */
import { useEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { focusRing } from '@/lib/interactive/tokens';
import { btn } from '@/components/ai/ui';
import type { Version } from './_api';

export function useVersionedForm<F>(server: F, version: Version | undefined) {
  const serverKey = JSON.stringify(server);   // `server` is a new object each render: follow its content
  const [f, setF] = useState<F>(server);
  const [start, setStart] = useState({ key: serverKey, version });
  const now = useRef({ f, start });
  now.current = { f, start };
  useEffect(() => {
    const { f: cur, start: s } = now.current;
    const dirty = JSON.stringify(cur) !== s.key;
    if (!dirty) setF(JSON.parse(serverKey) as F);
    if (!dirty || serverKey === s.key) setStart({ key: serverKey, version });
  }, [serverKey, version]);
  const dirty = JSON.stringify(f) !== start.key;
  return {
    f, setF, dirty, base: start.version,
    /** someone else changed the form's fields since this form was loaded, and this form has unsaved changes */
    stale: dirty && serverKey !== start.key,
    /** drop the unsaved changes: show the server's values */
    reload: () => { setF(JSON.parse(serverKey) as F); setStart({ key: serverKey, version }); },
    /** keep the unsaved changes over the newer values (the next save replaces them) */
    keepMine: () => setStart({ key: serverKey, version }),
    /** after a save: the form now is the saved values */
    savedAs: (form: F, v: Version | undefined) => { setF(form); setStart({ key: JSON.stringify(form), version: v }); },
  };
}

export function StaleNotice({ onReload, onKeep }: { onReload: () => void; onKeep: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }}
      data-dp-stale>
      <span className="mr-auto"><b>Changed by someone else</b> since you opened this. Your changes are still here.</span>
      <button type="button" className={`${btn} inline-flex items-center gap-1 bg-white`} style={{ borderColor: '#FCD34D', color: '#92400E' }} onClick={onReload}>
        <RefreshCw size={12} aria-hidden /> Reload theirs</button>
      <button type="button" className={`${btn} bg-white ${focusRing}`} style={{ borderColor: '#FCD34D', color: '#92400E' }} onClick={onKeep}>Keep mine</button>
    </div>
  );
}
