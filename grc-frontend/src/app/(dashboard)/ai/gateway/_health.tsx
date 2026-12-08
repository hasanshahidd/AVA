'use client';

/** Health tab: each route, model connection and model judged from its real traffic over the last 15 minutes
 *  (no background test calls). The thresholds the status uses are shown on the page. */
import { useQuery } from '@tanstack/react-query';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box } from '../../admin/ai-guardrails/_box';
import { HowThisWorks } from '../../helpdesk/_how';
import { HealthRules, HealthTable, type HealthRow } from '@/components/ai/health';
import { QK, errText, errorLabel, getHealth } from './_api';
import { Empty, Failed, Loading, when } from '@/components/ai/ui';

const opener = (filterKey: 'route' | 'model', openRequests: (f: Record<string, string>) => void) =>
  (r: HealthRow) => openRequests({ range: '24h', [filterKey]: String(r.id) });

export function HealthTab({ goRoutes, openRequests }: { goRoutes: () => void; openRequests: (f: Record<string, string>) => void }) {
  const q = useQuery({ queryKey: QK.health, queryFn: getHealth, refetchInterval: 30_000 });
  if (q.isError) return <Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} />;
  const d = q.data;
  if (!d) return <Loading what="route health" />;
  const t = d.thresholds;
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-health>
      <HowThisWorks compact>
        Health comes from your apps&apos; real calls over the last {t.window_minutes} minutes; the gateway sends no test traffic of its own.
        Only successes and provider faults count toward the error rate: refused keys, budget or rate limits, guardrail blocks and requests the provider rejected as malformed do not.
        Use <b>Test</b> on the Routes tab to try a route by hand. Updated {when(d.as_of)}.
      </HowThisWorks>
      <HealthRules t={t} />
      {!d.routes.length ? (
        <Box title="Routes">
          <Empty title="No routes yet." action={<button type="button" onClick={goRoutes} className={`text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Add a route</button>}>
            A route maps the model name your app sends to one of your AI model connections.
          </Empty>
        </Box>
      ) : <HealthTable title="Routes" what="Route" rows={d.routes} onOpen={opener('route', openRequests)} errLabel={errorLabel} ttft />}
      <HealthTable title="Model connections" what="Connection" rows={d.connections} errLabel={errorLabel} ttft />
      <HealthTable title="Models" what="Model" rows={d.models} onOpen={opener('model', openRequests)} errLabel={errorLabel} ttft />
    </div>
  );
}
