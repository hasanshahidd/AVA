'use client';

/** Health tab: each CAIVA AI feature and each model judged from its real calls over the last 15 minutes (no test
 *  traffic). The thresholds the status uses are shown on the page. */
import { useQuery } from '@tanstack/react-query';
import { HealthRules, HealthTable, type HealthRow } from '@/components/ai/health';
import { Failed, Loading, errText, when } from '@/components/ai/ui';
import { HowThisWorks } from '../../helpdesk/_how';
import { QK, getHealth } from './_api';

export function HealthTab({ openCalls }: { openCalls: (f: Record<string, string>) => void }) {
  const q = useQuery({ queryKey: QK.health, queryFn: getHealth, refetchInterval: 30_000 });
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d) return <Loading what="AI health" />;
  const t = d.thresholds;
  const opener = (key: 'feature' | 'model') => (r: HealthRow) => openCalls({ range: '24h', [key]: String(r.id) });
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-calls-health>
      <HowThisWorks compact>
        Health comes from CAIVA&apos;s real AI calls over the last {t.window_minutes} minutes; nothing sends test traffic.
        Only calls that reached the model count toward the error rate: calls a guardrail stopped are shown in the log but not counted.
        Pentest calls are passed through without the gateway and are not judged here. Updated {when(d.as_of)}.
      </HowThisWorks>
      <HealthRules t={t} />
      <HealthTable title="AI features" what="Feature" rows={d.features} onOpen={opener('feature')} />
      <HealthTable title="Models" what="Model" rows={d.models} onOpen={opener('model')} />
    </div>
  );
}
