'use client';

/**
 * Administration > Risk scoring: how every asset's risk score is built. Tabs: Scoring (main dimension weights,
 * PUT /risk-posture/weights, and connector data, PUT /risk-posture/telemetry/config, saved by the one Save in the
 * header) | Sync schedule (saves itself) | Final scores. Both saves are audited and Administrator only on the server;
 * everyone else sees it read-only. ?tab=scoring|sync|scores opens a tab; ?addField= and ?ai=1 open the Scoring tab.
 * Replaces the Risk Posture "Tune risk weights" popup; /risk-posture?weights=1 redirects here.
 */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, BookOpen, SlidersHorizontal } from 'lucide-react';
import { riskPostureApi } from '@/lib/api';
import { useToast } from '@/components/ui/ToastProvider';
import { usePermissions } from '@/hooks/usePermissions';
import { bustTelemetry, telemetryApi, type TelConfig } from '@/lib/interactive/telemetry';
import { T } from '@/lib/interactive/tokens';
import { MainCard, mainBody, mainFrom, mainValid, type Main, type WeightsResponse } from './_components/MainScore';
import AiGovernanceCard from './_components/AiGovernanceCard';
import ConnectorData from './_components/ConnectorData';
import SyncSchedule from './_components/SyncSchedule';
import FinalScores from './_components/FinalScores';
import Guide from './_components/Guide';
import { countDiff, errText, telProblems } from './_components/edit';

type Tab = 'scoring' | 'sync' | 'scores';
const TABS: { key: Tab; label: string }[] = [{ key: 'scoring', label: 'Scoring' }, { key: 'sync', label: 'Sync schedule' }, { key: 'scores', label: 'Final scores' }];

export default function RiskScoringPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const { hasPermission, isLoading: permsLoading } = usePermissions();
  const canEdit = hasPermission('compliance:scan:execute');

  const wq = useQuery<{ data: WeightsResponse }>({ queryKey: ['risk-weights'], queryFn: () => riskPostureApi.getWeights() });
  const cq = useQuery({ queryKey: ['risk-telemetry.config'], queryFn: telemetryApi.config });
  const [tab, setTab] = useState<Tab>('scoring');
  const [guide, setGuide] = useState(false);
  // ?tab=scoring|sync|scores opens that tab; ?addField=... and ?ai=1 open Scoring (ConnectorData opens the popup)
  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const t = p.get('tab');
    if (t === 'scoring' || t === 'sync' || t === 'scores') setTab(t);
    if (p.get('addField') || p.get('ai') === '1') setTab('scoring');
  }, []);
  const [main, setMain] = useState<Main | null>(null);
  const [cfg, setCfg] = useState<TelConfig | null>(null);
  const [saving, setSaving] = useState(false);
  useEffect(() => { if (wq.data?.data) setMain(mainFrom(wq.data.data)); }, [wq.data?.data]);
  useEffect(() => { if (cq.data) setCfg(cq.data.config); }, [cq.data]);

  const savedMain = useMemo(() => (wq.data?.data ? mainFrom(wq.data.data) : null), [wq.data?.data]);
  const mainChanges = main && savedMain ? countDiff(main, savedMain) : 0;
  const telChanges = cfg && cq.data ? countDiff(cfg, cq.data.config) : 0;
  const changes = mainChanges + telChanges;
  const editable = canEdit && !!cq.data?.can_edit;
  const mainOk = !main || mainValid(main);
  // connector data: each kind's bars and every connector's ticked shares must add up to 100
  const telIssues = cfg && cq.data ? telProblems(cfg, cq.data.types) : [];
  // the four card weights (Internal, EASM, AI governance, Connector data) add up to 100
  const cardsTotal = cfg ? cfg.internal_weight + cfg.easm_weight + cfg.ai_weight + cfg.weight : 100;
  const cardsOk = Math.abs(cardsTotal - 100) < 0.5;
  const scoringBad = !mainOk || telIssues.length > 0 || !cardsOk;

  // closing or reloading the tab with unsaved changes asks first
  useEffect(() => {
    if (!changes) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [changes]);

  const discard = () => {
    if (savedMain) setMain(savedMain);
    if (cq.data) setCfg(cq.data.config);
  };
  const save = async () => {
    setSaving(true);
    const errors: string[] = [];
    if (main && mainChanges) {
      try {
        await riskPostureApi.updateWeights(mainBody(main));
        qc.invalidateQueries({ queryKey: ['risk-weights'] });
      } catch (e) { errors.push(`Main score: ${errText(e, 'the server rejected the weights.')}`); }
    }
    if (cfg && telChanges) {
      try {
        await telemetryApi.save(cfg);
        bustTelemetry();
        for (const key of ['risk-telemetry.config', 'risk-posture.telemetry', 'risk-posture.asset']) qc.invalidateQueries({ queryKey: [key] });
      } catch (e) { errors.push(`Connector data: ${errText(e, 'the server rejected the connector settings.')}`); }
    }
    qc.invalidateQueries({ queryKey: ['risk-posture.dashboard'] });
    setSaving(false);
    if (errors.length) toast.toast({ title: 'Save failed', message: errors.join(' '), type: 'error' });
    else toast.toast({ title: 'Risk scoring saved', message: 'Scores recompute with the new settings. The change is in the audit log.', type: 'success' });
  };

  const loadError = wq.isError || cq.isError;
  const ready = !permsLoading && main && cfg && wq.data?.data && cq.data;
  const btn = 'rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50';

  return (
    <div className="flex min-h-0 flex-col gap-3 pb-6" data-risk-scoring-admin>
      <header className="sticky -top-4 z-20 -mx-1 -mt-4 flex flex-wrap items-end justify-between gap-3 border-b bg-white/95 px-1 pb-2.5 pt-5 backdrop-blur lg:-top-5 lg:-mt-5 lg:pt-6" style={{ borderColor: T.border }}>
        <div className="min-w-0">
          <nav aria-label="Breadcrumb" className="text-[11.5px]" style={{ color: T.muted }}>
            <Link href="/admin" className="hover:underline">Administration</Link> <span aria-hidden>›</span> Risk scoring
          </nav>
          <h1 className="flex items-center gap-2 text-[18px] font-bold leading-tight" style={{ color: T.text }}>
            <SlidersHorizontal size={17} style={{ color: T.base }} aria-hidden /> Risk scoring
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {changes > 0 ? (
            <span role="status" data-unsaved={changes} className="rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[11.5px] font-semibold text-amber-800">
              {changes} unsaved change{changes === 1 ? '' : 's'}
            </span>
          ) : null}
          {cfg ? (
            <span data-cards-total={cardsTotal} title="Internal assets + EASM + AI governance + Connector data must add up to 100%"
              className={`whitespace-nowrap rounded px-2 py-0.5 text-[11.5px] font-semibold tabular-nums ${cardsOk ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'}`}>
              {cardsOk ? 'Card weights 100% ✓' : `Card weights add up to ${cardsTotal}%: they must add up to 100%`}
            </span>
          ) : null}
          {!mainOk ? <span className="text-[11.5px] font-semibold" style={{ color: T.danger }}>Fields inside Internal assets / EASM must add up to 100%</span> : null}
          {telChanges > 0 && telIssues.length ? <span data-tel-issue className="text-[11.5px] font-semibold" style={{ color: T.danger }} title={telIssues.join('\n')}>{telIssues[0]}{telIssues.length > 1 ? ` (+${telIssues.length - 1} more)` : ''}</span> : null}
          <Link href="/risk-posture" data-action="open-risk-posture" className={`${btn} flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }}>
            Open Risk Posture <ArrowRight size={14} aria-hidden />
          </Link>
          <button type="button" onClick={() => setGuide(true)} data-action="guide" className={`${btn} flex items-center gap-1.5`} style={{ borderColor: T.border, color: T.ink2 }}>
            <BookOpen size={14} aria-hidden /> Guide
          </button>
          <button type="button" onClick={discard} disabled={!changes || saving} data-action="discard" className={btn} style={{ borderColor: T.border, color: T.ink2 }}>Discard</button>
          <button type="button" onClick={save} disabled={!canEdit || !changes || !mainOk || !cardsOk || saving || (telChanges > 0 && (!editable || telIssues.length > 0))} data-action="save"
            title="Saves the Scoring tab" className={`${btn} border-transparent text-white`} style={{ background: T.base }}>
            {saving ? 'Saving…' : 'Save'}
          </button>
        </div>
      </header>

      {!permsLoading && !canEdit ? (
        <p className="rounded border border-amber-200 bg-amber-50 px-2 py-1.5 text-xs text-amber-700">
          Read-only view: you need the <code>compliance:scan:execute</code> permission to change risk scoring.
        </p>
      ) : null}

      {loadError ? <p className="p-4 text-[13px]" style={{ color: T.danger }}>Risk scoring settings did not load. Try again in a moment.</p>
        : !ready ? <p className="p-4 text-[13px]" style={{ color: T.muted }}>Loading risk scoring…</p>
          : (
            <>
              <nav role="tablist" aria-label="Risk scoring sections" className="flex gap-1 border-b" style={{ borderColor: T.border }}>
                {TABS.map((t) => (
                  <button key={t.key} type="button" role="tab" aria-selected={tab === t.key} data-tab={t.key} onClick={() => setTab(t.key)}
                    className={`-mb-px flex items-center gap-1.5 border-b-2 px-3 py-1.5 text-[13px] font-semibold ${tab === t.key ? 'border-[#005B96] text-[#005B96]' : 'border-transparent text-slate-500 hover:text-slate-800'}`}>
                    {t.label}
                    {t.key === 'scoring' && scoringBad ? <span className="h-2 w-2 rounded-full bg-rose-600" title="Something here must be fixed before you can save" aria-label="needs fixing" /> : null}
                  </button>
                ))}
              </nav>
              {tab === 'scoring' ? (
                <>
                  {/* row 1: internal assets + EASM; row 2: AI governance; row 3: connector data. Each has its parent bar. */}
                  <div className="grid gap-3 lg:grid-cols-2">
                    <MainCard group="internal" main={main} setMain={setMain} data={wq.data!.data} canEdit={canEdit}
                      parent={cfg.internal_weight} setParent={(v) => setCfg({ ...cfg, internal_weight: v })} parentEditable={editable} />
                    <MainCard group="external" main={main} setMain={setMain} data={wq.data!.data} canEdit={canEdit}
                      parent={cfg.easm_weight} setParent={(v) => setCfg({ ...cfg, easm_weight: v })} parentEditable={editable} />
                  </div>
                  <AiGovernanceCard cfg={cfg} setCfg={setCfg} types={cq.data!.types} editable={editable} />
                  <ConnectorData cfg={cfg} setCfg={setCfg} defaults={cq.data!.defaults} types={cq.data!.types} editable={editable} />
                </>
              ) : tab === 'sync' ? <SyncSchedule /> : <FinalScores cfg={cfg} dirty={telChanges > 0} />}
            </>
          )}
      <Guide open={guide} onClose={() => setGuide(false)} />
    </div>
  );
}
