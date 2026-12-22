'use client';

import { useEffect, useRef, useState } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { BellRing, ChevronDown, LogOut, UserCircle, Users } from 'lucide-react';
import { usePermissions } from '@/hooks/usePermissions';
import Link from 'next/link';
import { apiClient } from '@/lib/api';
import GlobalSearch from '@/components/search/GlobalSearch';

const navIconProps = {
  size: 18,
  strokeWidth: 1.5,
};

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December'];

// The advisory detail's place in the hierarchy, shown in the global bar:
// Advisories / Region / Source / Year / Month. Reads the same advisory the detail
// page fetched (shared query cache), so it is instant and never blocks the page.
function AdvisoryBreadcrumb({ id }: { id: string }) {
  const { data } = useQuery({
    queryKey: ['advisory', Number(id)],
    queryFn: () => apiClient.get(`/advisories/${id}`).then((r) => r.data),
    enabled: !!id,
  });
  const a = data as {
    region?: string; origin?: string; source_name?: string;
    external_id?: string; published_at?: string; created_at?: string;
  } | undefined;
  const crumbs: string[] = [];
  if (a) {
    if (a.region && a.region !== 'Unclassified') crumbs.push(a.region);
    const issuer = a.origin === 'upload'
      ? ((a.external_id || '').replace(/\d.*$/, '').replace(/[-_.:\s]+$/, '').trim()
         || a.external_id || 'Uploaded document')
      : a.source_name;
    if (issuer) crumbs.push(issuer);
    const d = a.published_at || a.created_at;
    const dt = d ? new Date(d) : null;
    if (dt && !isNaN(dt.getTime())) { crumbs.push(String(dt.getFullYear())); crumbs.push(MONTHS[dt.getMonth()]); }
  }
  return (
    <div className="flex items-center gap-1.5 min-w-0 text-sm leading-none">
      <Link href="/advisories" className="font-medium text-[var(--color-muted)] truncate">Advisories</Link>
      {crumbs.map((c, i) => (
        <span key={i} className="flex items-center gap-1.5 min-w-0">
          <span className="text-[var(--color-muted)]">/</span>
          <span className={`truncate ${i === crumbs.length - 1 ? 'font-semibold text-[var(--color-text)]' : 'font-medium text-[var(--color-muted)]'}`}>{c}</span>
        </span>
      ))}
    </div>
  );
}

const PAGE_TITLES: Record<string, { title: string; subtitle?: string; section?: string }> = {
  '/vulnerabilities': { title: 'Vulnerability Register', subtitle: 'Track, manage, and remediate security vulnerabilities across your organization', section: 'Cybersecurity Assurance' },
  '/vulnerabilities/dashboard': { title: 'Vulnerability Dashboard', subtitle: 'Real-time security posture' },
  '/vulnerabilities/sla': { title: 'SLA Configuration' },
  '/vulnerabilities/reports': { title: 'Vulnerability Reports' },
  '/vulnerabilities/departments': { title: 'Department Management' },
  '/vulnerabilities/exceptions': { title: 'Exception Queue', subtitle: 'Cross-tenant exception review and approval workflow' },
  '/dashboard': { title: 'Dashboard', section: 'Cybersecurity Assurance' },
  '/search': { title: 'Search results', subtitle: 'Everything that matches your search, and what it relates to' },
  '/cyber-security': { title: 'Cyber Security', subtitle: 'Application security and security-operations maturity assessments' },
  '/nca': { title: 'NCA', subtitle: 'National Cybersecurity Authority — DCC, registers and audit plan' },
  '/governance': { title: 'Governance Overview', subtitle: 'Real-time policy, framework, and review posture' },
  '/governance/documents': { title: 'Documents', subtitle: 'Policy and document lifecycle management' },
  '/governance/documents/attestation': { title: 'Attestation', subtitle: 'Document acknowledgment campaigns' },
  '/governance/attestations': { title: 'Attestation', subtitle: 'Document acknowledgment campaigns' },
  '/governance/mappings': { title: 'Governance', subtitle: 'Policy and document lifecycle management' },
  '/governance/approvals': { title: 'Governance', subtitle: 'Policy and document lifecycle management' },
  '/governance/exceptions': { title: 'Governance', subtitle: 'Policy and document lifecycle management' },
  '/governance/reviews': { title: 'Governance', subtitle: 'Policy and document lifecycle management' },
  '/governance/workflows': { title: 'Governance', subtitle: 'Policy and document lifecycle management' },
  '/evidence': { title: 'Evidence Management' },
  '/frameworks': { title: 'Frameworks' },
  '/controls': { title: 'Control Catalog' },
  '/erm': { title: 'Enterprise Risk Management', subtitle: 'Comprehensive risk identification, assessment, and monitoring' },
  '/erm/risks': { title: 'Risk Register' },
  '/erm/risk-assessments': { title: 'Risk Assessments', subtitle: 'Manage and track risk assessment activities' },
  '/erm/rcsa/templates': { title: 'RCSA Templates', subtitle: 'Upload and download RCSA templates' },
  '/erm/analytics': { title: 'Advanced Risk Analytics', subtitle: 'Comprehensive risk analysis tools for enterprise risk intelligence' },
  '/erm/analytics/heatmap': { title: 'Interactive Risk Heat Map', subtitle: 'Visualize risk distribution across likelihood and impact dimensions' },
  '/erm/analytics/bowtie': { title: 'Bow-Tie Risk Analysis', subtitle: 'Visualize threats, controls, and consequences for any risk' },
  '/erm/analytics/scenario': { title: 'Scenario Analysis', subtitle: 'Model what-if scenarios to understand risk impact changes' },
  '/erm/analytics/aggregation': { title: 'Risk Aggregation', subtitle: 'Enterprise-wide risk aggregation and analysis' },
  '/erm/analytics/kri-triggers': { title: 'Automated KRI Triggers', subtitle: 'Real-time alerts for Key Risk Indicator threshold breaches' },
  '/erm/rcsa': { title: 'RCSA Dashboard', subtitle: 'Risk and control self-assessment overview' },
  '/compliance/assessments': { title: 'Assessment Control Center' },
  '/compliance/assessments/approvals': { title: 'Pending Approvals', subtitle: 'Compliance assessments awaiting review' },
  '/control-library': { title: 'Control Library' },
  '/auditor-portal': { title: 'Auditor Portal', subtitle: 'Review certification journeys, evidence, and compliance progress' },
  '/auditor-portal/statutory-audit': { title: 'Statutory Audit', subtitle: 'Register and track regulator requirements and audit observations' },
  '/assets': { title: 'IT Asset Inventory', subtitle: 'Manage and track IT assets with CIA ratings and valuations.', section: 'Cybersecurity Assurance' },
  '/asset-discovery': { title: 'IT Asset Discovery', subtitle: 'Find devices on the network, decide what to adopt, and see what changed.', section: 'Cybersecurity Assurance' },
  // No `section`: the page body starts with its tabs, so the bar carries the page name.
  '/agents': { title: 'Agents', subtitle: 'Install agents on hosts and databases, and watch the ones you installed.' },
  // No `section`: the page has no body heading of its own, so the bar carries the page name.
  '/licenses': { title: 'Licenses', subtitle: 'Software entitlements vs what is installed — compliance, exposure and renewals.' },
  '/risk-posture': { title: 'Assets Risk Posture', subtitle: 'Risk = weighted blend of vulnerabilities, hardening, control gap and business impact' },
  '/pentest': { title: 'AI Pentest' },
  '/advisories': { title: 'Security advisories', subtitle: 'CERT/vendor bulletins — each names the CVEs to check against your assets.' },
  '/integrations': { title: 'Integrations', subtitle: 'Configure and manage third-party integrations.' },
  '/integrations/connections': { title: 'Scanner Connections', subtitle: 'Manage vulnerability scanner connections and sync schedules.' },
  '/integrations/exceptions': { title: 'Integration Exceptions', subtitle: 'Review and manage integration exceptions.' },
  '/scan-flows/hosted': { title: 'Scan', subtitle: 'CAIVA drives your Nessus against IT inventory assets' },
  '/tasks': { title: 'Task Board' },
  '/reports': { title: 'Reports', subtitle: 'Explore datasets, build and share reports' },
  '/workflows': { title: 'Workflows', subtitle: 'Automate CAIVA: triggers, steps, approvals and run history' },
  '/reports/saved': { title: 'Saved Reports', subtitle: 'Manage, share and organize your report library' },
  '/admin': { title: 'Administration' },
  // the page renders its own H1, so the bar shows only the section (no duplicate heading)
  '/admin/ai-guardrails': { title: 'AI guardrails', section: 'Administration' },
  '/admin/ai-guardrails/activity': { title: 'AI guardrails', section: 'Administration' },
  '/admin/risk-scoring': { title: 'Risk scoring', section: 'Administration' },
  '/admin/ai-usage': { title: "CAIVA's own AI usage", section: 'Administration' },
  '/admin/advisory-automation': { title: 'Advisory automation', section: 'Cybersecurity Assurance' },
  '/is-projects': { title: 'IS Projects', subtitle: 'Track and manage information security projects across the organization' },
};

export default function Header() {
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();
  const [isUserMenuOpen, setIsUserMenuOpen] = useState(false);
  const userMenuRef = useRef<HTMLDivElement>(null);

  const { data: me } = useQuery({
    queryKey: ['current-user'],
    queryFn: () => apiClient.get('/auth/me').then((r) => r.data),
    staleTime: 0,
    refetchOnMount: 'always',
    refetchOnReconnect: 'always',
    refetchOnWindowFocus: true,
  });

  const currentUser = me?.user;
  const displayName = currentUser?.display_name || currentUser?.username || 'User';
  const tenantName = currentUser?.primary_tenant_name || 'Organization';
  const userEmail = currentUser?.email || '';
  const isAdmin = !!currentUser?.is_admin;
  const initials = displayName.charAt(0).toUpperCase();

  const [notifOpen, setNotifOpen] = useState(false);
  const notifRef = useRef<HTMLDivElement>(null);

  // Real workflow in-app notifications
  const { data: notifData, refetch: refetchNotifs } = useQuery({
    queryKey: ['workflow-notifications'],
    queryFn: () => apiClient.get('/workflows/notifications?limit=20').then((r) => ({
      items: (r.data?.items ?? []).map((n: { id: number; title: string; message: string | null; level: string; read: boolean; created_at: string }) => ({
        id: n.id, subject: n.title, message: n.message ?? '', notification_type: n.level, is_read: n.read, created_at: n.created_at,
      })),
    })),
    refetchInterval: 30000, // poll every 30s
    enabled: !!currentUser,
  });

  const notifications: Array<{id: number; subject: string; message: string; notification_type: string; is_read: boolean; created_at: string}> =
    notifData?.items ?? [];
  const unreadCount = notifications.filter((n) => !n.is_read).length;

  const markAllRead = async () => {
    try {
      await apiClient.post('/workflows/notifications/read-all');
      refetchNotifs();
    } catch {/* ignore */}
  };

  const markOneRead = async (id: number) => {
    try {
      await apiClient.post(`/workflows/notifications/${id}/read`);
      refetchNotifs();
    } catch {/* ignore */}
  };

  const timeAgo = (iso: string) => {
    const normalized = iso && !/[zZ]|[+-]\d\d:\d\d$/.test(iso) ? `${iso}Z` : iso;
    const diff = Math.floor((Date.now() - new Date(normalized).getTime()) / 1000);
    if (Number.isNaN(diff) || diff < 60) return 'now';
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
  };

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (notifRef.current && !notifRef.current.contains(event.target as Node)) {
        setNotifOpen(false);
      }
      if (userMenuRef.current && !userMenuRef.current.contains(event.target as Node)) {
        setIsUserMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Help Desk (rd-flows): personal notification preferences live in the user menu, not the Help Desk sidebar
  const canHelpDesk = usePermissions().hasPermission('helpdesk:tickets:view');
  const handleLogout = async () => {
    try {
      await apiClient.post('/auth/logout');
    } catch (error) {
      console.error('Logout failed:', error);
    }
    localStorage.clear();
    sessionStorage.clear(); // Clear permission cache so next user gets fresh permissions
    queryClient.clear();
    setIsUserMenuOpen(false);
    router.push('/login');
    router.refresh();
  };

  return (
    <header className="top-nav flex h-12 items-center justify-between px-4 lg:px-5">
      <div className="flex-1 min-w-0 px-1">
        {(() => {
          const info = PAGE_TITLES[pathname ?? ''];
          // Asset detail pages (/assets/<id>) have no static entry — show the
          // section breadcrumb here so the page needs no second bar of its own.
          if (!info && /^\/assets\/[^/]+$/.test(pathname ?? '')) {
            return (
              <div className="flex items-center gap-1.5 min-w-0 text-sm leading-none">
                <span className="font-medium text-[var(--color-muted)] truncate" title="Cybersecurity Assurance">Cybersecurity Assurance</span>
                <span className="text-[var(--color-muted)]">/</span>
                <Link href="/assets" className="shrink-0 whitespace-nowrap font-semibold text-[var(--color-text)]">IT Asset Inventory</Link>
              </div>
            );
          }
          // Pentest run workspace (/pentest/runs/<id>) has no static entry — show
          // the run-identity breadcrumb so the otherwise-empty top bar is used.
          if (!info && /^\/pentest\/runs\/[^/]+$/.test(pathname ?? '')) {
            const rid = (pathname ?? '').split('/').pop();
            return (
              <div className="flex items-center gap-1.5 min-w-0 text-sm leading-none">
                <Link href="/pentest" className="font-medium text-[var(--color-muted)] truncate">AI Pentest</Link>
                <span className="text-[var(--color-muted)]">/</span>
                <span className="font-semibold text-[var(--color-text)] truncate">Run #{rid}</span>
              </div>
            );
          }
          // Help Desk pages have no PAGE_TITLES entry and render their own body
          // header, so the global bar sat empty. Show a section breadcrumb
          // (Help Desk / <section> / <page or #id>) so the bar tracks where you are.
          if (!info && (pathname ?? '').startsWith('/helpdesk')) {
            const parts = (pathname ?? '').split('/').filter(Boolean); // ['helpdesk','tickets','80']
            const LABEL: Record<string, string> = {
              dashboard: 'Dashboard', tickets: 'Tickets', incidents: 'Incidents', problems: 'Problems',
              changes: 'Changes', 'service-requests': 'Service requests', agents: 'Agents',
              customers: 'Customers', contacts: 'Contacts', kb: 'Knowledge base', canned: 'Saved replies & macros',
              catalogue: 'Service catalogue', cmdb: 'CMDB', governance: 'Governance', settings: 'Settings',
              report: 'Report an issue', request: 'Request something', 'my-requests': 'My requests',
              'my-approvals': 'My approvals',
            };
            const seg = parts[1] || '';
            const id = parts[2] || '';
            let section = 'Agent Console';
            let crumb = LABEL[seg] || (seg ? seg[0].toUpperCase() + seg.slice(1) : '');
            if (seg === 'portal') { section = 'Portal'; crumb = LABEL[id] || 'Portal'; }
            else if (seg === 'admin') { section = 'Service Desk Admin'; crumb = LABEL[id] || ''; }
            else if (seg === 'settings') { section = 'Service Desk Admin'; crumb = 'Settings'; }
            else if (seg === 'integrations') { section = 'Service Desk Admin'; crumb = 'Integrations'; }
            else if (seg === 'customers' || seg === 'contacts') section = 'Service Desk Admin';
            else if (seg === 'changes' && id === 'calendar') crumb = 'Change calendar';
            else if (seg === 'tickets' && id) crumb = `Ticket #${id}`;
            else if (['incidents', 'problems', 'changes', 'service-requests'].includes(seg) && id) crumb = `${LABEL[seg]} #${id}`;
            return (
              <div className="flex items-center gap-1.5 min-w-0 text-sm leading-none">
                <Link href="/helpdesk" className="font-medium text-[var(--color-muted)] truncate">Help Desk</Link>
                <span className="text-[var(--color-muted)]">/</span>
                <span className="font-medium text-[var(--color-muted)] truncate">{section}</span>
                {crumb && <><span className="text-[var(--color-muted)]">/</span><span className="font-semibold text-[var(--color-text)] truncate">{crumb}</span></>}
              </div>
            );
          }
          // Match history full page — breadcrumb instead of an empty bar.
          if (!info && (pathname ?? '') === '/advisories/history') {
            return (
              <div className="flex items-center gap-1.5 min-w-0 text-sm leading-none">
                <Link href="/advisories" className="font-medium text-[var(--color-muted)] truncate">Advisories</Link>
                <span className="text-[var(--color-muted)]">/</span>
                <span className="font-semibold text-[var(--color-text)] truncate">Match history</span>
              </div>
            );
          }
          // Advisory detail (/advisories/<id>): show the hierarchy path the list
          // uses — Advisories / Region / Source / Year / Month — in the global bar.
          if (!info && /^\/advisories\/\d+$/.test(pathname ?? '')) {
            return <AdvisoryBreadcrumb id={(pathname ?? '').split('/').pop() as string} />;
          }
          if (!info) return null;
          // Pages that render their own big heading in the body (redesign kit)
          // get a breadcrumb here instead of a repeated title+subtitle, so the
          // page name doesn't appear twice on screen.
          if (info.section) {
            // Section label only — the page name lives in the body <h1>, so we
            // deliberately don't repeat the title here (no double heading).
            return (
              <div className="flex items-center min-w-0 text-sm leading-none">
                <span className="font-medium text-[var(--color-muted)] truncate" title={info.section}>{info.section}</span>
              </div>
            );
          }
          return (
            <div className="flex items-baseline gap-2 min-w-0">
              {/* the title never truncates: the subtitle gives way first (V4 F15 "Exception …", "Assets Ri…") */}
              <span className="shrink-0 whitespace-nowrap text-[15px] font-bold text-[var(--color-text)] leading-none">{info.title}</span>
              {info.subtitle && (
                <span className="hidden min-w-0 xl:block text-[11px] text-[var(--color-muted)] truncate" title={info.subtitle}>{info.subtitle}</span>
              )}
            </div>
          );
        })()}
      </div>

      <div className="ml-3 flex items-center gap-2.5">
        {/* Global search: field + Ctrl+K palette (docs/interactive/SEARCH.md) */}
        <GlobalSearch />
        {/* Notification bell */}
        <div className="relative" ref={notifRef}>
          <button
            type="button"
            onClick={() => setNotifOpen((p) => !p)}
            className="relative rounded-md p-1.5 text-[var(--color-text-muted)] transition-colors hover:bg-[var(--color-subtle)] hover:text-[var(--color-text)]"
            aria-label="Notifications"
          >
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
              <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.73 21a2 2 0 0 1-3.46 0" />
            </svg>
            {unreadCount > 0 && (
              <span className="absolute -top-0.5 -right-0.5 flex h-4 w-4 items-center justify-center rounded-full bg-red-500 text-[10px] font-bold text-white leading-none">
                {unreadCount}
              </span>
            )}
          </button>
          {notifOpen && (
            <div className="absolute right-0 z-50 mt-2 w-80 rounded-lg border border-gray-200 bg-white shadow-xl">
              <div className="flex items-center justify-between px-4 py-2.5 border-b border-gray-100">
                <span className="text-sm font-semibold text-gray-800">Notifications</span>
                <div className="flex items-center gap-2">
                  {unreadCount > 0 && (
                    <span className="rounded-full bg-red-100 px-2 py-0.5 text-xs font-bold text-red-600">{unreadCount} new</span>
                  )}
                  {unreadCount > 0 && (
                    <button onClick={markAllRead} className="text-xs text-blue-600 hover:underline">Mark all read</button>
                  )}
                </div>
              </div>
              <div className="divide-y divide-gray-50 max-h-72 overflow-y-auto">
                {notifications.length === 0 ? (
                  <div className="px-4 py-6 text-center text-xs text-gray-400">No notifications</div>
                ) : (
                  notifications.map((n) => {
                    // A message ending "Open: /path" (AI policies, workflows) opens that page; other links stay text.
                    const m = /\n*Open: (\/[^\s]*)\s*$/.exec(n.message);
                    const go = m?.[1];
                    const text = m ? n.message.slice(0, m.index) : n.message;
                    return (
                    <div
                      key={n.id}
                      role={go ? 'link' : undefined}
                      tabIndex={go ? 0 : undefined}
                      className={`flex gap-3 px-4 py-3 text-xs cursor-pointer ${!n.is_read ? 'bg-blue-50' : 'bg-white'} ${go ? 'hover:bg-gray-50' : ''}`}
                      onClick={() => { if (!n.is_read) markOneRead(n.id); if (go) { setNotifOpen(false); router.push(go); } }}
                      onKeyDown={(e) => { if (go && e.key === 'Enter') { if (!n.is_read) markOneRead(n.id); setNotifOpen(false); router.push(go); } }}
                    >
                      <span className={`mt-0.5 h-2 w-2 flex-shrink-0 rounded-full ${
                        n.notification_type === 'error' ? 'bg-red-500' :
                        n.notification_type === 'warning' ? 'bg-yellow-500' :
                        n.notification_type === 'success' ? 'bg-green-500' : 'bg-blue-500'
                      } ${n.is_read ? 'opacity-30' : ''}`} />
                      <div className="flex-1 min-w-0">
                        <p className={`font-medium leading-snug truncate ${!n.is_read ? 'text-gray-800' : 'text-gray-500'}`}>{n.subject}</p>
                        {text && <p className="mt-0.5 text-gray-500 leading-snug whitespace-pre-line">{text}</p>}
                        <p className="mt-0.5 text-gray-400">{timeAgo(n.created_at)}{go && <span className="ml-2 font-semibold text-blue-600">Open</span>}</p>
                      </div>
                    </div>
                    );
                  })
                )}
              </div>
            </div>
          )}
        </div>

        {/* User avatar + menu */}
        <div className="relative" ref={userMenuRef}>
          <button
            type="button"
            onClick={() => setIsUserMenuOpen((prev) => !prev)}
            className="flex items-center gap-2 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 py-1 text-[var(--color-text)] transition-colors hover:bg-[var(--color-subtle)]"
            aria-label="User menu"
            aria-expanded={isUserMenuOpen}
          >
            <span className="flex h-7 w-7 items-center justify-center rounded-full bg-blue-600 text-white text-sm font-bold flex-shrink-0">
              {initials}
            </span>
            <ChevronDown
              size={14}
              className={`text-[var(--color-text-muted)] transition-transform ${isUserMenuOpen ? 'rotate-180' : ''}`}
            />
          </button>

          {isUserMenuOpen && (
            <div className="absolute right-0 z-50 mt-2 w-64 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] shadow-lg">
              <div className="border-b border-[var(--color-border)] px-3 py-2.5">
                <p className="text-sm font-semibold text-[var(--color-text)]">{displayName}</p>
                {userEmail && (
                  <p className="mt-0.5 text-xs text-[var(--color-text-muted)]">{userEmail}</p>
                )}
                <p className="mt-1 text-xs text-[var(--color-text-muted)]">{tenantName}</p>
              </div>

              <div className="py-1">
                <button
                  type="button"
                  onClick={() => {
                    setIsUserMenuOpen(false);
                    router.push('/users');
                  }}
                  className="flex w-full items-center gap-2 px-3 py-2 text-sm text-[var(--color-text)] transition-colors hover:bg-[var(--color-subtle)]"
                >
                  <Users size={16} className="text-[var(--color-text-muted)]" />
                  Users
                </button>

                {isAdmin && (
                  <button
                    type="button"
                    onClick={() => {
                      setIsUserMenuOpen(false);
                      router.push('/admin/users');
                    }}
                    className="flex w-full items-center gap-2 px-3 py-2 text-sm text-[var(--color-text)] transition-colors hover:bg-[var(--color-subtle)]"
                  >
                    <UserCircle size={16} className="text-[var(--color-text-muted)]" />
                    Admin Users
                  </button>
                )}

                {canHelpDesk && (
                  <button
                    type="button"
                    onClick={() => {
                      setIsUserMenuOpen(false);
                      router.push('/helpdesk/my-notifications');
                    }}
                    className="flex w-full items-center gap-2 px-3 py-2 text-sm text-[var(--color-text)] transition-colors hover:bg-[var(--color-subtle)]"
                  >
                    <BellRing size={16} className="text-[var(--color-text-muted)]" />
                    My notification settings
                  </button>
                )}

                <button
                  type="button"
                  onClick={handleLogout}
                  className="flex w-full items-center gap-2 px-3 py-2 text-sm text-rose-600 transition-colors hover:bg-rose-50"
                >
                  <LogOut size={16} />
                  Logout
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
