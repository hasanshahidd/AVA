'use client';

/**
 * A code repository's AI tab extras (§8.15): "Download ML-BOM" (GET /ai-inventory/ml-bom/{id}, CycloneDX 1.6) and the
 * GitHub push webhook card (GET/POST /ai-inventory/repo-webhooks/{id}, pentest:scan:execute like the endpoints).
 * The webhook URL and secret come back once from Set up / Rotate and are never readable again.
 */
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Copy, Download, Loader2 } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import { copyText } from '@/components/agents/SoftwareAgentInstall';
import { blobErrorMessage, saveBlob } from '@/lib/reportingExtrasApi';
import { downloadMlBom, repoWebhookKey, repoWebhookStatus, setupRepoWebhook, webhookUrl, type RepoWebhookSetup } from './aiApi';

const BTN = 'inline-flex cursor-pointer items-center gap-1.5 rounded-[8px] border px-3 py-1.5 text-[12px] font-semibold disabled:cursor-default disabled:opacity-60';
const BTN_MAIN = `${BTN} border-[#2E63A8] bg-[#2E63A8] text-white hover:bg-[#25528C]`;
const BTN_PLAIN = `${BTN} border-[#D5DAE3] bg-white text-[#334155] hover:bg-[#F6F8FB]`;

/** backend datetimes are naive UTC */
const when = (iso?: string | null) => (iso ? new Date(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`).toLocaleString() : '');

export function MlBomButton({ assetId }: { assetId: number }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const go = async () => {
    setBusy(true);
    setErr(null);
    try {
      saveBlob(await downloadMlBom(assetId), `ml-bom-asset-${assetId}.cdx.json`);
    } catch (e) {
      setErr(await blobErrorMessage(e, 'The ML-BOM could not be built. Try again.'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="inline-flex items-center gap-2">
      <button type="button" onClick={go} disabled={busy} data-ai-mlbom={assetId} className={BTN_PLAIN}
        title="This repository's AI libraries, models and MCP servers as a CycloneDX 1.6 ML-BOM">
        {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />}Download ML-BOM
      </button>
      {err && <span className="text-[11.5px] text-[#B23A3A]">{err}</span>}
    </span>
  );
}

function CopyField({ label, value, testId }: { label: string; value: string; testId: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div>
      <div className="mb-0.5 text-[11px] font-semibold text-[#475569]">{label}</div>
      <div className="flex items-center gap-1.5">
        <code data-ai-webhook-field={testId} className="min-w-0 flex-1 truncate rounded-[6px] border border-[#E2E5EC] bg-[#F8FAFC] px-2 py-1 font-mono text-[11.5px] text-[#0F172A]" title={value}>{value}</code>
        <button type="button" aria-label={`Copy ${label}`} className={BTN_PLAIN}
          onClick={async () => { setCopied(await copyText(value)); setTimeout(() => setCopied(false), 1500); }}>
          <Copy className="h-3.5 w-3.5" />{copied ? 'Copied' : 'Copy'}
        </button>
      </div>
    </div>
  );
}

function OneTimeSecret({ s }: { s: RepoWebhookSetup }) {
  return (
    <div data-ai-webhook-secret className="mt-2.5 space-y-2 rounded-[10px] border border-[#F2D9A6] bg-[#FFFBF2] p-3">
      <p className="m-0 text-[12px] font-semibold text-[#9A6410]">Copy these now. They are shown once and cannot be read again (Rotate makes new ones).</p>
      <CopyField label="Payload URL" value={webhookUrl(s.path)} testId="url" />
      <CopyField label="Secret" value={s.secret} testId="secret" />
      <ol className="m-0 list-decimal space-y-0.5 pl-5 text-[12px] text-[#334155]">
        <li>On GitHub, open the repository, then Settings, then Webhooks, then Add webhook.</li>
        <li>Paste the Payload URL. Set Content type to <code>application/json</code>.</li>
        <li>Paste the Secret.</li>
        <li>Under &quot;Which events&quot;, choose &quot;Just the push event&quot;. Keep Active ticked, then Add webhook.</li>
      </ol>
      <p className="m-0 text-[11.5px] text-[#64748B]">Each push to the default branch then queues a repository scan, which re-reads the AI in this repository.</p>
    </div>
  );
}

export function RepoWebhookCard({ assetId }: { assetId: number }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: repoWebhookKey(assetId), queryFn: () => repoWebhookStatus(assetId) });
  const [busy, setBusy] = useState(false);
  const [confirmRotate, setConfirmRotate] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [shown, setShown] = useState<RepoWebhookSetup | null>(null);
  const st = q.data;

  const setup = async () => {
    setBusy(true);
    setErr(null);
    try {
      setShown(await setupRepoWebhook(assetId));
      setConfirmRotate(false);
      await qc.invalidateQueries({ queryKey: repoWebhookKey(assetId) });
    } catch (e: any) { // eslint-disable-line @typescript-eslint/no-explicit-any
      setErr(e?.response?.data?.detail ? String(e.response.data.detail) : 'The webhook could not be set up. Try again.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section data-ai-repo-webhook={assetId} className="rounded-[10px] border border-[#E2E5EC] p-3">
      <h4 className="m-0 text-[12.5px] font-bold text-[#0F172A]">GitHub push webhook</h4>
      {q.isLoading ? (
        <div className="mt-1 flex items-center gap-2 text-[12px] text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" />Reading the webhook…</div>
      ) : q.isError || !st ? (
        <p className="m-0 mt-1 text-[12px] text-[#B23A3A]">The webhook status could not be loaded. Reload the page to try again.</p>
      ) : !st.supported ? (
        <p className="m-0 mt-1 text-[12px] text-[#64748B]">This repository was uploaded as a folder, so there is nothing to clone on push. Scan it from its git URL to use a webhook.</p>
      ) : (
        <>
          <p className="m-0 mt-1 text-[12px] text-[#475569]" data-ai-webhook-state={st.configured ? 'configured' : 'none'}>
            {!st.configured ? 'Not set up. Set one up to re-scan this repository on every push to its default branch.'
              : st.last_delivery_at ? <>Last delivery {when(st.last_delivery_at)}: <span className="font-semibold">{st.last_result || 'no result recorded'}</span></>
                : <>Set up {when(st.created_at)}. No delivery from GitHub yet.</>}
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            {!st.configured ? (
              <button type="button" onClick={setup} disabled={busy} className={BTN_MAIN}>{busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Set up</button>
            ) : confirmRotate ? (
              <>
                <span className="text-[12px] text-[#9A6410]">Rotating replaces the URL and secret. GitHub deliveries fail until you paste the new ones.</span>
                <button type="button" onClick={setup} disabled={busy} className={BTN_MAIN}>{busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Rotate now</button>
                <button type="button" onClick={() => setConfirmRotate(false)} disabled={busy} className={BTN_PLAIN}>Cancel</button>
              </>
            ) : (
              <button type="button" onClick={() => setConfirmRotate(true)} className={BTN_PLAIN}>Rotate</button>
            )}
          </div>
          {err && <p className="m-0 mt-1.5 text-[12px] text-[#B23A3A]">{err}</p>}
          {shown && <OneTimeSecret s={shown} />}
        </>
      )}
    </section>
  );
}

/** Both, laid out for the repository's AI tab; the webhook card only for who may start scans. */
export function RepoAiTools({ assetId }: { assetId: number }) {
  const { hasPermission } = usePermissions();
  return (
    <div className="space-y-2.5 border-b border-[#EEF1F4] px-3.5 py-2.5" data-ai-repo-tools={assetId}>
      <MlBomButton assetId={assetId} />
      {hasPermission('pentest:scan:execute') && <RepoWebhookCard assetId={assetId} />}
    </div>
  );
}
