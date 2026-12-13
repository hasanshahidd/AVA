'use client';

export const dynamic = 'force-dynamic';

/**
 * Agents: its own page under IT Asset (was the long /admin/agents page, also stuffed into Discovery's Add connection
 * popup). Three tabs, each a link (?tab=), so Back, reload, Ctrl+click and shared links land on the same tab.
 * /admin/agents redirects here with its query (next.config.js), so old links and ?f.* filters keep working.
 */
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { agentsApi } from '@/lib/api';
import { softwareAgentsApi } from '@/lib/interactive/softwareAgents';
import { useTabParam } from '@/lib/useTabParam';
import AgentsWorkspace, { type AgentsView } from '../admin/agents/_workspace';

const TABS: { id: AgentsView; label: string }[] = [
  { id: 'installed', label: 'Installed agents' },
  { id: 'install', label: 'Install an agent' },
  { id: 'host', label: 'Read by the host agent' },
];

export default function AgentsPage() {
  const [tab] = useTabParam<AgentsView>('installed', TABS.map((t) => t.id));
  // same query keys as the tab bodies, so these counts cost no extra request
  const agents = useQuery({ queryKey: ['agents'], queryFn: async () => (await agentsApi.list()).data as { items: { status: string }[] }, refetchInterval: 5000 });
  const lib = useQuery({ queryKey: ['agent-library'], queryFn: softwareAgentsApi.library, staleTime: 60000 });
  const count: Record<AgentsView, number | undefined> = {
    installed: agents.data?.items.filter((a) => a.status !== 'revoked' && a.status !== 'expired').length,
    install: lib.data?.agents.filter((a) => a.read_by !== 'host' && a.built).length,
    host: lib.data?.agents.filter((a) => a.read_by === 'host').length,
  };
  return (
    <div className="flex h-full min-h-0 flex-col">
      <nav className="flex shrink-0 gap-6 border-b border-slate-200 bg-white px-5" role="tablist" aria-label="Agents" data-agents-tabs>
        {TABS.map((t) => (
          <Link key={t.id} href={`/agents?tab=${t.id}`} scroll={false} role="tab" aria-selected={tab === t.id} data-agents-tab={t.id}
            className={`-mb-px inline-flex items-center gap-1.5 border-b-2 py-3 text-[13px] ${tab === t.id ? 'border-[#005B96] font-semibold text-[#014A81]' : 'border-transparent font-medium text-slate-500 hover:text-slate-900'}`}>
            {t.label}
            {count[t.id] !== undefined && <span className="rounded-full bg-slate-100 px-1.5 py-px text-[11px] font-semibold text-slate-600">{count[t.id]}</span>}
          </Link>
        ))}
      </nav>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <AgentsWorkspace view={tab} />
      </div>
    </div>
  );
}
