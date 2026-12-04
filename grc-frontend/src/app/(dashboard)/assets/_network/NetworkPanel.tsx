'use client';

/** IT Asset Inventory -> Network map: the diagram plus the monitoring around it (alarms, traps / syslog,
 * maintenance windows, settings). The sub-view lives in the URL (?nv=) so a notification can link to it. */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { Activity, Bell, Briefcase, Building2, CalendarClock, FileCode2, Inbox, Network, Route, Settings2, Sparkles } from 'lucide-react';
import { netmonApi } from '@/lib/netmonApi';
import NetworkMapPanel from './NetworkMap';
import Alarms from './Alarms';
import Events from './Events';
import Maintenance from './Maintenance';
import MonSettings from './MonSettings';
import Configs from './Configs';
import Traffic from './Traffic';
import PathTrace from './PathTrace';
import Services, { ServiceFilter, useServiceHighlight } from './Services';
import Sites from './Sites';
import Assistant from './Assistant';

const VIEWS = [
  { key: 'map', label: 'Map', icon: Network },
  { key: 'alarms', label: 'Alarms', icon: Bell },
  { key: 'traffic', label: 'Traffic', icon: Activity },
  { key: 'trace', label: 'Path trace', icon: Route },
  { key: 'services', label: 'Services', icon: Briefcase },
  { key: 'events', label: 'Traps & syslog', icon: Inbox },
  { key: 'maintenance', label: 'Maintenance', icon: CalendarClock },
  { key: 'configs', label: 'Configs', icon: FileCode2 },
  { key: 'sites', label: 'Sites', icon: Building2 },
  { key: 'settings', label: 'Settings', icon: Settings2 },
] as const;
type View = typeof VIEWS[number]['key'];

export default function NetworkPanel() {
  const sp = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const raw = sp?.get('nv') ?? 'map';
  const view: View = VIEWS.some((v) => v.key === raw) ? raw as View : 'map';
  const go = (v: View, svc?: number | null) => {
    const n = new URLSearchParams(sp?.toString() ?? '');
    if (v === 'map') n.delete('nv'); else n.set('nv', v);
    if (svc) n.set('svc', String(svc)); else n.delete('svc');      // map: highlight this business service
    router.replace(`${path}?${n}`, { scroll: false });
  };
  const counts = useQuery({ queryKey: ['netmon', 'alarms', 'active', '', ''], refetchInterval: 30_000,
    queryFn: () => netmonApi.alarms({ state: 'active' }).then((r) => r.data) });
  const s = counts.data?.summary;
  const urgent = (s?.critical ?? 0) + (s?.major ?? 0);
  const svc = Number(sp?.get('svc')) || null;
  const svcHighlight = useServiceHighlight(view === 'map' ? svc : null, () => go('map'));
  const [asking, setAsking] = useState(false);
  return (
    <div className="flex flex-col gap-3">
      <nav className="flex items-center gap-2 border-b border-[#E2E5EC]" aria-label="Network views">
        {/* one row at every width: the tabs scroll sideways (no visible scrollbar) instead of wrapping */}
        <div className="flex min-w-0 flex-1 gap-0.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden" role="tablist">
        {VIEWS.map(({ key, label, icon: Icon }) => (
          <button key={key} type="button" role="tab" aria-selected={view === key} onClick={() => go(key)}
            className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap border-b-2 px-2 pb-2 pt-1 text-[13px] ${view === key ? 'border-[#28578F] font-semibold text-[#0F172A]' : 'border-transparent text-[#64748B] hover:text-[#0F172A]'}`}>
            <Icon size={14} aria-hidden />{label}
            {key === 'alarms' && !!s?.active && <span className={`rounded-full px-1.5 text-[11px] font-semibold ${urgent ? 'bg-[#FDECEC] text-[#991B1B]' : 'bg-[#F1F5F9] text-[#475569]'}`}
              aria-label={`${s.active} active alarms`}>{s.active}</span>}
          </button>))}
        </div>
        <button type="button" onClick={() => setAsking(!asking)} aria-expanded={asking} aria-label="Ask about your network" title="Ask about your network"
          className={`mb-1.5 inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-[9px] border px-3 text-[12.5px] font-medium ${asking ? 'border-[#28578F] bg-[#EAF1F9] text-[#28578F]' : 'border-[#D7DCE3] bg-white text-[#28578F] hover:bg-[#F8FAFC]'}`}>
          <Sparkles size={14} aria-hidden /><span className="2xl:hidden">Ask</span><span className="hidden 2xl:inline">Ask about your network</span></button>
      </nav>
      <div className={asking ? 'grid items-start gap-3 2xl:grid-cols-[minmax(0,1fr)_380px]' : ''}>
      {asking && <div className="2xl:order-2"><Assistant onClose={() => setAsking(false)} /></div>}
      <div className="min-w-0 2xl:order-1">
      {view === 'map' ? <NetworkMapPanel alarms={counts.data?.items ?? []} onAlarms={() => go('alarms')}
          highlight={svcHighlight} toolbar={<>
            <ServiceFilter value={svc} onChange={(id) => go('map', id)} />
            <button type="button" onClick={() => go('trace')} className="inline-flex h-8 items-center gap-1 rounded-[8px] px-2 text-[12px] font-medium text-[#28578F] hover:bg-[#F1F5F9]"><Route size={14} aria-hidden />Trace a path</button></>} />
        : view === 'traffic' ? <Traffic />
        : view === 'trace' ? <PathTrace alarms={counts.data?.items ?? []} onAlarms={() => go('alarms')} />
        : view === 'services' ? <Services onShowOnMap={(id) => go('map', id)} />
        : view === 'sites' ? <Sites />
        : view === 'alarms' ? <Alarms />
        : view === 'events' ? <Events onAlarm={() => go('alarms')} />
        : view === 'maintenance' ? <Maintenance />
        : view === 'configs' ? <Configs />
        : <MonSettings />}
      </div>
      </div>
    </div>
  );
}
