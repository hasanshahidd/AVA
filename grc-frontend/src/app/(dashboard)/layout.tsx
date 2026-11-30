import Sidebar from '@/components/layout/Sidebar';
import Header from '@/components/layout/Header';
import AuthGuard from '@/components/AuthGuard';
import RouteGuard from '@/components/RouteGuard';
import IdleLogout from '@/components/IdleLogout';
import NavProgress from '@/components/layout/NavProgress';
import { GuideProvider, GuidePanel } from '@/components/guide';
import { InteractiveRoot } from '@/components/interactive';
import { LevelSearchHost } from '@/components/search/LevelSearch';

export default function DashboardLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <AuthGuard>
      <GuideProvider>
        {/* Interactive kit: drill drawer, page cross-filter, context menu + peek (docs/interactive/KIT.md). */}
        <InteractiveRoot>
        <div className="platform-ui compact-density cw-dashboard flex h-screen overflow-hidden bg-[var(--color-subtle)]">
          <NavProgress />
          <Sidebar />
          <div className="flex flex-1 flex-col overflow-hidden">
            <Header />
            {/* relative: <main> is the containing block for absolutely-positioned content
                (sr-only text, overlays). Without it they resolve to the viewport, escape
                main's overflow clip and stretch the DOCUMENT — a second scrollbar plus a
                white void under the shell. */}
            <main className="relative flex-1 overflow-auto bg-[var(--color-subtle)] p-4 lg:p-5 scrollbar-thin">
              {/* The module / sub-module search bar of pages that do not bring their own (docs/interactive/SEARCH-LEVELS.md). */}
              <RouteGuard><LevelSearchHost>{children}</LevelSearchHost></RouteGuard>
            </main>
          </div>
          {/* Idle-timeout sentinel — reads the tenant's policy and logs the
              user out after the configured window of no activity. */}
          <IdleLogout />
          {/* Guide mode slide-over — renders nothing until a marker is clicked. */}
          <GuidePanel />
        </div>
        </InteractiveRoot>
      </GuideProvider>
    </AuthGuard>
  );
}

