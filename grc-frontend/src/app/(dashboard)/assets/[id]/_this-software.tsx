'use client';

/**
 * The "This software" Overview page of a software asset tracked from a host (Track as asset): what is known about
 * it, and its actions: scan again with its login (recorded in history), its agent and its login, and "Finish adding
 * its login" when the connection wizard was opened for it but never finished (reopens the wizard bound to this asset).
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

export function ThisSoftwareCard({ card, assetId }: { card: any; assetId: number }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ tone: 'ok' | 'bad'; text: string } | null>(null);
  const [finish, setFinish] = useState(false);
  const [agentOpen, setAgentOpen] = useState(false);   // switch to the agent path
  const [agentless, setAgentless] = useState(false);   // switch an agent-tracked asset to an agentless login scan
  const [loginOpen, setLoginOpen] = useState(false);   // a database agent: change where its login comes from
  const refresh = () => [4000, 12000, 30000].forEach((t) => window.setTimeout(() => qc.invalidateQueries({ queryKey: ['asset-detail', assetId] }), t));

  async function again(kind: 'login') {
    setBusy(kind); setMsg(null);
    try {
      await apiClient.post(`/assets/${assetId}/software-scan-again`, { kind });
      await compliancePluginsApi.scanAll({ asset_id: assetId });
      setMsg({ tone: 'ok', text: 'Its CIS scan has started; results show on the Compliance tab.' });
      refresh();
    } catch (e: any) {
      setMsg({ tone: 'bad', text: errText(e) });
    } finally { setBusy(null); }
  }

  return (
    <>
      <Card title={card.title} meta={<span className="text-[11px] text-[#8a95a1]">{card.note}</span>}>
        <div data-this-software>
          {card.fields.map((f: any, i: number) => (
            <Row key={i} label={f.label} tone={f.tone}
              value={f.href ? <Link href={f.href} className="font-semibold text-[#005B96] hover:underline">{f.value}</Link> : f.value} />
          ))}
        </div>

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
          {card.hasLogin && (
            <button type="button" className={BTN} disabled={!!busy} onClick={() => again('login')} data-software-action="login">
              {busy === 'login' && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Scan again with its login
            </button>
          )}
        </div>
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
