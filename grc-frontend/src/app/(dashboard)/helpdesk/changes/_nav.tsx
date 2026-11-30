"use client";

/** owner 30 Nov: Change calendar and Releases are tabs inside Changes (not sidebar entries), each saying what it is.
 *  Private file: not a route. */
import Link from "next/link";
import { usePathname } from "next/navigation";

export const CHANGE_TABS = [
  { href: "/helpdesk/changes", label: "Changes", sub: "Every change and where it is in its steps." },
  { href: "/helpdesk/changes/calendar", label: "Calendar", sub: "When approved changes are scheduled, with clashes and freeze periods flagged." },
  { href: "/helpdesk/releases", label: "Releases", sub: "Groups of changes shipped together, with their readiness." },
];

export function ChangesNav() {
  const path = usePathname() || "";
  const on = CHANGE_TABS.slice().reverse().find((t) => path === t.href || path.startsWith(`${t.href}/`)) ?? CHANGE_TABS[0];
  return (
    <div>
      <nav aria-label="Changes" className="flex gap-1 border-b border-[#E2E5EC]">
        {CHANGE_TABS.map((t) => (
          <Link key={t.href} href={t.href} aria-current={t === on ? "page" : undefined}
            className={`-mb-px border-b-2 px-3 py-2 text-[13px] font-semibold ${t === on ? "border-[#005B96] text-[#005B96]" : "border-transparent text-[#64748B] hover:text-[#0F172A]"}`}>
            {t.label}
          </Link>
        ))}
      </nav>
      <p className="m-0 mt-1.5 text-[12px] text-[#64748B]">{on.sub}</p>
    </div>
  );
}
