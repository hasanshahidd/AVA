"use client";

/**
 * Help Desk local layout kit (matches the GRC interactive kit's look; swap for the shared kit once the
 * branches merge): an area shell with breadcrumbs, a header band and a left sub-nav; KPI tiles that
 * always drill; a card with a header band; a right-side drawer; a boxed empty state with one action.
 * Private file: not a route.
 */
import { Suspense, useEffect, type ReactNode } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ArrowUpRight, ChevronRight, X, type LucideIcon } from "lucide-react";
import { activeItem, type NavGroup, type NavItem } from "./_subpages";

// ── area shell ──────────────────────────────────────────────────────────────
export function AreaShell({ area, areaHref, icon: Icon, subtitle, groups, icons, counts, activeKey, children }: {
  area: string;
  areaHref: string;
  icon: LucideIcon;
  subtitle: string;
  groups: NavGroup[];
  icons?: Record<string, LucideIcon>;
  /** Badge per item key (e.g. connectors per category). */
  counts?: Record<string, number | undefined>;
  /** When the active item depends on more than the path (e.g. ?cat=), the caller names it. */
  activeKey?: string | null;
  children: ReactNode;
}) {
  const path = usePathname() || "";
  const active = activeKey !== undefined
    ? groups.flatMap((x) => x.items).find((i) => i.key === activeKey) ?? null
    : activeItem(groups, path);
  return (
    <div className="flex flex-col gap-4 text-[#0F172A]">
      <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-[12px] text-[#64748B]">
        <Link href="/helpdesk/tickets" className="hover:text-[#005B96] hover:underline">Help Desk</Link>
        <ChevronRight size={13} className="text-[#CBD5E1]" />
        <Link href={areaHref} className="hover:text-[#005B96] hover:underline">{area}</Link>
        {active && (<><ChevronRight size={13} className="text-[#CBD5E1]" /><span className="font-semibold text-[#0F172A]">{active.label}</span></>)}
      </nav>
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#E2E5EC] bg-white px-5 py-3.5">
        <div className="flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl bg-[#005B96]/10 text-[#005B96]"><Icon size={21} strokeWidth={1.75} /></div>
          <div>
            <h1 className="m-0 text-[18px] font-semibold">{area}{active && <span className="font-normal text-[#64748B]"> · {active.label}</span>}</h1>
            <p className="m-0 text-[12.5px] text-[#64748B]">{subtitle}</p>
          </div>
        </div>
      </header>
      {/* qa7 #21: one fixed 220px column that never truncates (labels wrap, full name as tooltip) and a fluid,
          min-w-0 content area; below 1100px the sub-nav is a section dropdown above the content */}
      <SectionPicker groups={groups} active={active} />
      <div className="flex gap-4">
        <aside className="hidden w-[220px] shrink-0 self-start min-[1100px]:sticky min-[1100px]:top-4 min-[1100px]:block min-[1100px]:max-h-[calc(100vh-7rem)] min-[1100px]:overflow-y-auto">
          <div className="flex flex-col gap-y-3 rounded-xl border border-[#E2E5EC] bg-white p-2">
            {groups.map((grp) => (
              <div key={grp.label}>
                <div className="px-2.5 pb-1 pt-1.5 text-[10.5px] font-bold uppercase tracking-wider text-[#94A3B8]">{grp.label}</div>
                {grp.items.map((it) => <NavLink key={it.key + it.href} it={it} on={active?.href === it.href} Icon={icons?.[it.key]} count={counts?.[it.key]} />)}
              </div>
            ))}
          </div>
        </aside>
        <main className="min-w-0 flex-1 rounded-xl border border-[#E2E5EC] bg-white p-4">
          <Suspense fallback={<div className="py-20 text-center text-slate-400">Loading…</div>}>{children}</Suspense>
        </main>
      </div>
    </div>
  );
}

/** Below 1100px: the sub-nav as one section dropdown (the same links, grouped). */
function SectionPicker({ groups, active }: { groups: NavGroup[]; active: NavItem | null }) {
  const router = useRouter();
  return (
    <label className="flex items-center gap-2 min-[1100px]:hidden">
      <span className="shrink-0 text-[12px] font-semibold text-[#475569]">Section</span>
      <select value={active?.href ?? ""} onChange={(e) => e.target.value && router.push(e.target.value)}
        className="min-w-0 flex-1 rounded-[9px] border border-[#E2E5EC] bg-white px-3 py-2 text-[13px] text-[#0F172A] outline-none focus:border-[#005B96]">
        {!active && <option value="">Choose a section…</option>}
        {groups.map((grp) => (
          <optgroup key={grp.label} label={grp.label}>
            {grp.items.map((it) => (
              <option key={it.key + it.href} value={it.href}>{it.label}{it.elsewhere ? ` (in ${it.elsewhere})` : ""}</option>
            ))}
          </optgroup>
        ))}
      </select>
    </label>
  );
}

function NavLink({ it, on, Icon, count }: { it: NavItem; on: boolean; Icon?: LucideIcon; count?: number }) {
  return (
    <Link href={it.href} aria-current={on ? "page" : undefined}
      title={it.elsewhere ? `Managed in ${it.elsewhere}: opens ${it.elsewhere} → ${it.label}` : it.label}
      className={`flex items-center gap-2 rounded-[9px] px-2.5 py-1.5 text-[12.5px] font-semibold transition ${
        on ? "bg-[#005B96]/10 text-[#005B96]" : "text-[#475569] hover:bg-[#F6F7FB] hover:text-[#0F172A]"}`}>
      {Icon && <Icon size={14} className="shrink-0" />}
      <span className="min-w-0 flex-1 break-words leading-snug">{it.label}</span>
      {count != null && <span className={`rounded-full px-1.5 text-[10.5px] font-bold ${on ? "bg-[#005B96] text-white" : "bg-[#EEF1F5] text-[#475569]"}`}>{count}</span>}
      {it.elsewhere && <ArrowUpRight size={13} className="shrink-0 text-[#94A3B8]" aria-label={`in ${it.elsewhere}`} />}
    </Link>
  );
}

// ── KPI strip ───────────────────────────────────────────────────────────────
type Tone = "default" | "good" | "warn" | "bad";
const TONE: Record<Tone, string> = { default: "text-[#0F172A]", good: "text-emerald-700", warn: "text-amber-700", bad: "text-rose-700" };

export function KpiStrip({ children }: { children: ReactNode }) {
  return <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">{children}</div>;
}

/** A number that always opens exactly its records (`href`) or the place it is set (`onClick`). */
export function KpiTile({ label, value, sub, hint, href, onClick, tone = "default" }: {
  label: string; value: ReactNode; sub?: string; hint: string; href?: string; onClick?: () => void; tone?: Tone;
}) {
  const body = (
    <>
      <div className="text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]">{label}</div>
      <div className={`mt-0.5 text-[22px] font-semibold leading-tight ${TONE[tone]}`}>{value}</div>
      {sub && <div className="text-[11.5px] text-[#64748B]">{sub}</div>}
    </>
  );
  const cls = "block rounded-xl border border-[#E2E5EC] bg-[#FAFBFD] px-3.5 py-2.5 text-left transition hover:border-[#005B96] hover:bg-white hover:shadow-sm cursor-pointer";
  if (href) return <Link href={href} title={hint} className={cls}>{body}</Link>;
  return <button type="button" title={hint} onClick={onClick} className={`${cls} w-full`}>{body}</button>;
}

// ── card ────────────────────────────────────────────────────────────────────
export function Card({ title, subtitle, actions, children }: { title: string; subtitle?: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-[#E2E5EC] bg-white">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EEF1F5] px-4 py-2.5">
        <div>
          <h3 className="m-0 text-[13.5px] font-bold text-[#0F172A]">{title}</h3>
          {subtitle && <p className="m-0 text-[12px] text-[#64748B]">{subtitle}</p>}
        </div>
        {actions}
      </div>
      <div className="p-4">{children}</div>
    </section>
  );
}

export const BoxLabel = ({ children }: { children: ReactNode }) => (
  <div className="mb-1.5 text-[10.5px] font-bold uppercase tracking-wider text-[#64748B]">{children}</div>
);

// ── empty state ─────────────────────────────────────────────────────────────
export function EmptyCta({ icon: Icon, title, hint, action }: { icon: LucideIcon; title: string; hint: string; action?: ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed border-[#CBD5E1] bg-[#FAFBFD] px-6 py-10 text-center">
      <Icon size={26} className="mx-auto mb-2 text-[#94A3B8]" />
      <p className="m-0 font-semibold text-[#334155]">{title}</p>
      <p className="mx-auto mb-0 mt-1 max-w-md text-[12.5px] text-[#64748B]">{hint}</p>
      {action && <div className="mt-4 flex justify-center">{action}</div>}
    </div>
  );
}

// ── drawer ──────────────────────────────────────────────────────────────────
export function Drawer({ title, subtitle, onClose, footer, children }: {
  title: string; subtitle?: string; onClose: () => void; footer?: ReactNode; children: ReactNode;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && !e.defaultPrevented && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/30" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label={title} onClick={(e) => e.stopPropagation()}
        className="flex h-full w-full max-w-[520px] flex-col bg-white shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-[#EEF1F5] px-5 py-3.5">
          <div className="min-w-0">
            <h2 className="m-0 text-[15px] font-semibold text-[#0F172A]">{title}</h2>
            {subtitle && <p className="m-0 mt-0.5 text-[12px] text-[#64748B]">{subtitle}</p>}
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-[#94A3B8] hover:bg-[#F6F7FB]"><X size={16} /></button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>
        {footer && <div className="flex items-center justify-end gap-2 border-t border-[#EEF1F5] px-5 py-3">{footer}</div>}
      </div>
    </div>
  );
}

/** A friendly not-found for an unknown sub-page segment. */
export function UnknownSubpage({ icon, home, homeLabel }: { icon: LucideIcon; home: string; homeLabel: string }) {
  return <EmptyCta icon={icon} title="This page does not exist" hint="The link may be old. Pick a page from the list on the left."
    action={<Link href={home} className="inline-flex h-8 items-center rounded-[9px] bg-[#005B96] px-3 text-[12.5px] font-semibold text-white hover:bg-[#014A81]">{homeLabel}</Link>} />;
}
