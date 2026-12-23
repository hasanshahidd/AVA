'use client';

/** Set up: download the CAIVA Data Guard extension (GET …/browser/extension.zip), install it on the PCs and give it
 *  this server and a key through the browser's managed policy (GET …/browser/setup: the Chrome and Edge JSON). */
import { useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Download } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { Failed, Loading, Segmented, primary } from '@/components/ai/ui';
import { useToast } from '@/components/ui/ToastProvider';
import { QK, downloadExtension, errText, getSetup } from './_api';
import { Box, CopyButton } from './_parts';

const asText = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v ?? {}, null, 2));

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="grid grid-cols-[28px_minmax(0,1fr)] gap-3">
      <span className="grid h-7 w-7 place-items-center rounded-full text-[13px] font-bold text-white" style={{ background: T.base }} aria-hidden>{n}</span>
      <div className="flex min-w-0 flex-col gap-2 pt-0.5">
        <h3 className="m-0 text-[13.5px] font-bold" style={{ color: T.text }}><span className="sr-only">Step {n}: </span>{title}</h3>
        {children}
      </div>
    </li>
  );
}

export function SetupBox() {
  const { toast } = useToast();
  const q = useQuery({ queryKey: QK.setup, queryFn: getSetup, staleTime: 5 * 60_000 });
  const [browser, setBrowser] = useState<'chrome' | 'edge'>('chrome');
  const [busy, setBusy] = useState(false);
  const download = async () => {
    setBusy(true);
    try { await downloadExtension(); } catch (e) { toast({ title: 'Download failed', message: errText(e, 'download'), type: 'error' }); } finally { setBusy(false); }
  };
  const json = q.data ? asText(browser === 'chrome' ? q.data.chrome_policy_json : q.data.edge_policy_json) : '';
  const p = 'm-0 text-[12.5px]';
  return (
    <Box title="Set up the extension" sub="CAIVA Data Guard for Google Chrome and Microsoft Edge. It only checks AI websites, and never sends what people typed.">
      <ol className="m-0 flex list-none flex-col gap-5 p-4">
        <Step n={1} title="Download the extension">
          <p className={p} style={{ color: T.ink2 }}>To try it on one PC: unzip it, open <code>chrome://extensions</code> (or <code>edge://extensions</code>), turn on Developer mode and choose <b>Load unpacked</b>.</p>
          <div><button type="button" onClick={download} disabled={busy} className={primary} style={{ background: T.base }}>
            <Download size={14} aria-hidden /> {busy ? 'Downloading…' : 'Download CAIVA Data Guard (.zip)'}</button></div>
        </Step>
        <Step n={2} title="Install it on every PC">
          <p className={p} style={{ color: T.ink2 }}>
            Publish it for your organization and force-install it with Group Policy or Intune (the <code>ExtensionInstallForcelist</code> policy), so staff cannot remove it.
            The read-me in the zip has the steps.
          </p>
          {q.data?.extension_id_note && <p className={p} style={{ color: T.muted }}>{q.data.extension_id_note}</p>}
        </Step>
        <Step n={3} title="Give it this server and a key">
          <p className={p} style={{ color: T.ink2 }}>
            Add this as the extension&apos;s managed policy (Group Policy or Intune). Replace <code>&lt;paste key&gt;</code> with a key from Keys above.
          </p>
          {q.isLoading ? <Loading what="the policy" /> : q.isError || !q.data ? <Failed message={errText(q.error, 'load')} onRetry={() => q.refetch()} /> : (
            <div className="flex flex-col gap-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Segmented label="Browser" value={browser} options={[{ value: 'chrome', label: 'Chrome' }, { value: 'edge', label: 'Edge' }]} onChange={setBrowser} />
                <CopyButton text={json} what={`the ${browser === 'chrome' ? 'Chrome' : 'Edge'} policy`} />
              </div>
              <pre className="m-0 max-h-[260px] overflow-auto rounded-lg border p-3 font-mono text-[12px] leading-relaxed" style={{ borderColor: T.border, background: T.subtle, color: T.text }}
                tabIndex={0} aria-label={`${browser === 'chrome' ? 'Chrome' : 'Edge'} policy`}>{json}</pre>
              {q.data.server_url_hint && <p className={p} style={{ color: T.muted }}>Server address: <code className="select-all">{q.data.server_url_hint}</code></p>}
            </div>
          )}
        </Step>
      </ol>
    </Box>
  );
}
