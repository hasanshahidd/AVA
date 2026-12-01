'use client';

/**
 * The "This software" Overview page of a software asset tracked from a host (Track as asset): what its own
 * scan found, the CVEs NVD lists for its version (shown with their source; not scan findings), and its actions:
 * scan again without a login / with its login (both recorded in history), and "Finish adding its login" when the
 * connection wizard was opened for it but never finished (reopens the wizard bound to this asset).
 */
import { useState } from 'react';
import Link from 'next/link';
import { useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import apiClient, { compliancePluginsApi } from '@/lib/api';
import { SoftwareSetupDrawer } from '@/components/assets/SoftwareSetupDrawer';
import { SoftwareAgentPanel } from '@/components/assets/SoftwareAgentPanel';
import { SoftwareAgentInstall } from '@/components/assets/SoftwareAgentInstall';
import { LOGIN_ENGINE } from '@/components/assets/AgentLoginChoice';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { Card, Row } from './_telemetry-cards';

/* eslint-disable @typescript-eslint/no-explicit-any */
const errText = (e: any) => { const d = e?.response?.data?.detail; return typeof d === 'string' ? d : d?.message || e?.message || 'It did not start.'; };
const BTN = 'inline-flex items-center gap-1.5 rounded-md border border-[#C9DCEA] bg-white px-3 py-1.5 text-[12px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] disabled:opacity-60';
const SEV: Record<string, string> = { critical: '#b23a3a', high: '#c2410c', medium: '#a16207', low: '#4b5563' };

export function ThisSoftwareCard({ card, assetId }: { card: any; assetId: number }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ tone: 'ok' | 'bad'; text: string } | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [finish, setFinish] = useState(false);
  const [agentOpen, setAgentOpen] = useState(false);   // switch to the agent path
  const [agentless, setAgentless] = useState(false);   // switch an agent-tracked asset to an agentless login scan
  const [loginOpen, setLoginOpen] = useState(false);   // a database agent: change where its login comes from
  const refresh = () => [4000, 12000, 30000].forEach((t) => window.setTimeout(() => qc.invalidateQueries({ queryKey: ['asset-detail', assetId] }), t));

  async function again(kind: 'surface' | 'login', confirmed = false) {
    setBusy(kind); setMsg(null);
    try {
      await apiClient.post(`/assets/${assetId}/software-scan-again`, { kind, confirm_remote_scan: confirmed });
      setConfirm(null);
      if (kind === 'login') await compliancePluginsApi.scanAll({ asset_id: assetId });
      setMsg({ tone: 'ok', text: kind === 'login' ? 'Its CIS scan has started; results show on the Compliance tab.' : 'The scan without a login has started; this page updates when it ends.' });
      refresh();
    } catch (e: any) {
      if (e?.response?.status === 409 && kind === 'surface') setConfirm(errText(e));
      else setMsg({ tone: 'bad', text: errText(e) });
    } finally { setBusy(null); }
  }

  const known = card.known;
  return (
    <>
      <Card title={card.title} meta={<span className="text-[11px] text-[#8a95a1]">{card.note}</span>}>
        <div data-this-software>
          {card.fields.map((f: any, i: number) => (
            <Row key={i} label={f.label} tone={f.tone}
              value={f.href ? <Link href={f.href} className="font-semibold text-[#005B96] hover:underline">{f.value}</Link> : f.value} />
          ))}
        </div>

        {known && (
          <div className="mt-3 border-t border-[#f0f3f5] pt-2.5" data-known-cves>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="text-[12px] font-semibold text-[#0f1f2b]">Known CVEs for this version (from NVD)</span>
              <span className="text-[11.5px] text-[#6b7787]">{known.total == null ? 'not looked up' : `${known.total} listed${known.total > (known.items?.length ?? 0) ? `, worst ${known.items.length} shown` : ''}`}</span>
            </div>
            {known.note && <p className="m-0 mt-1 text-[11.5px] text-[#7a6427]">{known.note}</p>}
            {(known.items ?? []).length > 0 && (
              <div className="mt-1.5 flex max-h-40 flex-wrap gap-1.5 overflow-y-auto">
                {known.items.map((c: any) => (
                  <a key={c.cve_id} href={`https://nvd.nist.gov/vuln/detail/${c.cve_id}`} target="_blank" rel="noreferrer"
                    className="rounded border border-[#e3e8ec] bg-white px-1.5 py-0.5 font-mono text-[11px] hover:border-[#005B96]"
                    style={{ color: SEV[c.severity] || '#0f1f2b' }} title={[c.severity, c.score, c.published].filter(Boolean).join(' · ')}>
                    {c.cve_id}{c.score != null ? ` · ${c.score}` : ''}
                  </a>
                ))}
              </div>
            )}
            <p className="m-0 mt-1.5 text-[11px] text-[#8a95a1]">
              Source: NVD, looked up by CPE <span className="font-mono">{known.cpe}</span>{known.fetched_at ? ` on ${String(known.fetched_at).slice(0, 10)}` : ''}.
              These are listed for the version; nothing on the host was observed, so they are not counted as findings in Vulnerabilities.
            </p>
          </div>
        )}

        {card.agent && card.agentLogin === 'saved' && (
          <p className={'m-0 mt-2 text-[12px] ' + (card.agentLoginTest && !card.agentLoginTest.ok ? 'text-rose-800' : 'text-slate-600')} data-agent-login-status={card.agentLoginTest ? (card.agentLoginTest.ok ? 'ok' : 'failed') : 'untested'}>
            Its login: saved in CAIVA{card.agentLoginLabel ? ` (${card.agentLoginLabel})` : ''} · {card.agentLoginTest
              ? <>tested by the agent at {new Date(card.agentLoginTest.at.endsWith('Z') ? card.agentLoginTest.at : card.agentLoginTest.at + 'Z').toLocaleString()} · {card.agentLoginTest.ok ? 'OK' : `failed: ${card.agentLoginTest.error || 'the agent could not sign in'}`}</>
              : 'not tested by the agent yet (it tests it before its next report)'}
          </p>
        )}
        <div className="mt-3 flex flex-wrap gap-2 border-t border-[#f0f3f5] pt-2.5" data-software-actions>
          {card.awaiting && card.hostId && (
            <button type="button" className={BTN} onClick={() => setFinish(true)} data-software-action="finish">Finish adding its login</button>
          )}
          {card.hostId && !card.agent && (
            <button type="button" className={BTN} onClick={() => setAgentOpen(true)} data-software-action="agent">Install its CAIVA agent</button>
          )}
          {card.hostId && card.agent && card.agentKey && LOGIN_ENGINE[card.agentKey] && (
            <button type="button" className={BTN} onClick={() => setLoginOpen(true)} data-software-action="agent-login">
              Change the agent{'’'}s login{card.agentLogin === 'saved' ? ` (saved: ${card.agentLoginLabel || 'login'})` : card.agentLogin === 'prompt' ? ' (entered on the server)' : ''}
            </button>
          )}
          {card.hostId && card.agent && !card.hasLogin && (
            <button type="button" className={BTN} onClick={() => setAgentless(true)} data-software-action="agentless">Scan it agentless (with a login)</button>
          )}
          {card.hostId && (
            <button type="button" className={BTN} disabled={!!busy || card.scanning} onClick={() => again('surface')} data-software-action="surface">
              {(busy === 'surface' || card.scanning) && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{card.scanning ? 'Scanning without a login…' : 'Scan again without a login'}
            </button>
          )}
          {card.hasLogin && (
            <button type="button" className={BTN} disabled={!!busy} onClick={() => again('login')} data-software-action="login">
              {busy === 'login' && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Scan again with its login
            </button>
          )}
        </div>
        {confirm && (
          <div className="mt-2 rounded-md border border-amber-200 bg-amber-50 p-2.5 text-[12px] text-amber-900" data-software-confirm>
            {confirm}{' '}
            <button type="button" className="font-semibold text-[#005B96] hover:underline" onClick={() => again('surface', true)}>Continue</button>{' · '}
            <button type="button" className="font-semibold text-[#005B96] hover:underline" onClick={() => setConfirm(null)}>Cancel</button>
          </div>
        )}
        {msg && <p className={'m-0 mt-2 text-[12px] ' + (msg.tone === 'ok' ? 'text-emerald-800' : 'text-rose-800')} data-software-msg>{msg.text}</p>}
      </Card>

      {agentOpen && card.hostId && (
        <SoftwareAgentPanel open onClose={() => setAgentOpen(false)} assetId={assetId} hostAssetId={card.hostId}
          softwareKey={card.softwareKey || card.softwareName} softwareName={card.softwareName} />
      )}
      {loginOpen && card.hostId && (
        <RightSlidePanel isOpen onClose={() => { setLoginOpen(false); qc.invalidateQueries({ queryKey: ['asset-detail', assetId] }); }}
          title={card.softwareName} subtitle={`Asset #${assetId} · the agent's login`} width="w-full max-w-2xl">
          <div className="space-y-2" data-agent-login-panel={assetId}>
            <p className="m-0 text-[12.5px] text-slate-600">A saved login is fetched and tested by the running agent before its next report. Entering it on the server needs a new install command (New command), re-run there.</p>
            <SoftwareAgentInstall softwareKey={card.agentKey} softwareName={card.softwareName} hostAssetId={card.hostId} childAssetId={assetId}
              hostIp={card.hostIp} initialLogin={card.agentLogin} dbPort={card.agentPort} changeLogin />
          </div>
        </RightSlidePanel>
      )}
      {agentless && card.hostId && (
        <SoftwareSetupDrawer open onClose={() => setAgentless(false)} hostAssetId={card.hostId} resumeChild={assetId}
          entry={{ software_key: card.softwareKey, name: card.softwareName }}
          onComplete={() => qc.invalidateQueries({ queryKey: ['asset-detail', assetId] })} />
      )}
      {finish && card.hostId && (
        <SoftwareSetupDrawer open onClose={() => setFinish(false)} hostAssetId={card.hostId} resumeChild={assetId}
          entry={{ software_key: card.softwareKey, name: card.softwareName }}
          onComplete={() => qc.invalidateQueries({ queryKey: ['asset-detail', assetId] })} />
      )}
    </>
  );
}
