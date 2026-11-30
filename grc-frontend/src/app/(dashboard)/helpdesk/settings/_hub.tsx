"use client";

/** r15: one Settings page = a tab strip (`?tab=`, each tab a Link so Back steps through tabs), the active tab's
 *  one-line description, then its editor (the existing section component, unchanged). Private file: not a route. */
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { settingsHref, type SettingsPage } from "../_subpages";
import { SETTINGS_TABS_UI } from "./_registry";

export function SettingsTabsPage({ page }: { page: SettingsPage }) {
  const sp = useSearchParams();
  const tab = page.tabs.find((x) => x.key === sp?.get("tab")) ?? page.tabs[0];
  const Panel = SETTINGS_TABS_UI[tab.key];
  return (
    <div className="flex flex-col gap-3">
      {page.tabs.length > 1 && (
        <div role="tablist" aria-label={`${page.label} sections`} className="-mx-4 -mt-4 flex flex-wrap gap-x-1 border-b border-[#E2E5EC] px-3 pt-1.5">
          {page.tabs.map((x) => {
            const on = x.key === tab.key;
            return (
              <Link key={x.key} role="tab" aria-selected={on} href={settingsHref(x.key) ?? "#"} title={x.desc} scroll={false}
                className={`-mb-px inline-flex items-center rounded-t-lg border-b-2 px-3 py-2 text-[13px] font-semibold transition ${
                  on ? "border-[#005B96] bg-[#005B96]/5 text-[#005B96]" : "border-transparent text-[#64748B] hover:bg-[#F6F7FB] hover:text-[#0F172A]"}`}>
                {x.label}
              </Link>
            );
          })}
        </div>
      )}
      <p className="m-0 text-[12.5px] text-[#64748B]">{tab.desc}</p>
      {Panel ? <Panel key={tab.key} /> : null}
    </div>
  );
}
