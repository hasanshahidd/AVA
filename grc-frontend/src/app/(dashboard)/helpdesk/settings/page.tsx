"use client";

/**
 * Help Desk — Settings hub. A single admin area (Frappe-style) with a left
 * section-nav and every entity's Create / Edit / Delete buttons. Deep-linkable
 * via ?tab=<key>. Each section is a self-contained component in _sections.tsx.
 */
import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import {
  Settings, Building2, UserCog, CircleDot,
  ListChecks, Tag, Flag, FileText, Timer, Star, Mail, Inbox, BellRing,
} from "lucide-react";
import { PageHeader } from "../_ui";
import {
  GeneralSection, AgentsSection, AgentStatusesSection,
  DepartmentsSection, TicketTypesSection, TicketStatusesSection, PrioritiesSection,
  FeedbackSection, SlaSection,
} from "./_sections";
import { TemplatesSection } from "./_templates";
import { CustomFieldsSection } from "./_custom_fields";
import { RcaSettingsSection, RcaIcon } from "./_rca";
import { AiAssistSettingsSection } from "./_ai_assist";
import { TagsSection } from "./_tags";
import { EmailTabs } from "./_mail_rules";
import { ChannelPostsSection } from "./_channel_posts";

const TABS: { key: string; label: string; icon: any; render: () => JSX.Element }[] = [
  { key: "general", label: "General", icon: Settings, render: () => <GeneralSection /> },
  { key: "email", label: "Email", icon: Mail, render: () => <EmailTabs /> },
  { key: "notifications", label: "Notifications", icon: BellRing, render: () => <ChannelPostsSection /> },
  { key: "agents", label: "Agents", icon: UserCog, render: () => <AgentsSection /> },
  { key: "agent-statuses", label: "Agent statuses", icon: CircleDot, render: () => <AgentStatusesSection /> },
  { key: "departments", label: "Departments", icon: Building2, render: () => <DepartmentsSection /> },
  { key: "ticket-statuses", label: "Ticket statuses", icon: ListChecks, render: () => <TicketStatusesSection /> },
  { key: "ticket-types", label: "Ticket types", icon: Tag, render: () => <TicketTypesSection /> },
  { key: "priorities", label: "Priorities", icon: Flag, render: () => <PrioritiesSection /> },
  { key: "tags", label: "Tags", icon: Tag, render: () => <TagsSection /> },
  { key: "templates", label: "Templates", icon: FileText, render: () => <TemplatesSection /> },
  { key: "custom-fields", label: "Custom fields", icon: FileText, render: () => <CustomFieldsSection /> },
  { key: "sla", label: "SLA & business hours", icon: Timer, render: () => <SlaSection /> },
  { key: "feedback", label: "Feedback options", icon: Star, render: () => <FeedbackSection /> },
  { key: "rca", label: "AI root cause analysis", icon: RcaIcon, render: () => <div className="flex flex-col gap-6"><RcaSettingsSection /><AiAssistSettingsSection /></div> },
];

function SettingsInner() {
  const router = useRouter();
  const params = useSearchParams();
  const initial = params.get("tab") || "departments";
  const [active, setActive] = useState(TABS.some((t) => t.key === initial) ? initial : "departments");

  const go = (key: string) => {
    setActive(key);
    router.replace(`/helpdesk/settings?tab=${key}`, { scroll: false });
  };
  const current = TABS.find((t) => t.key === active) || TABS[0];

  return (
    <div className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={Settings} title="Help Desk settings" subtitle="Set up departments, agents, ticket config and SLAs. Teams and roles live in Administration." />
      <div className="flex flex-col gap-5 lg:flex-row">
        <nav className="flex shrink-0 flex-row flex-wrap gap-1 lg:sticky lg:top-4 lg:max-h-[calc(100vh-7rem)] lg:w-56 lg:flex-col lg:self-start lg:overflow-y-auto">
          {TABS.map((t) => {
            const Icon = t.icon;
            const on = t.key === active;
            return (
              <button key={t.key} onClick={() => go(t.key)}
                className={`inline-flex items-center gap-2 rounded-[9px] px-3 py-2 text-left text-[12.5px] font-semibold transition ${
                  on ? "bg-[#005B96]/10 text-[#005B96]" : "text-[#64748B] hover:bg-[#F6F7FB] hover:text-[#334155]"
                }`}>
                <Icon size={15} /> {t.label}
              </button>
            );
          })}
          {/* mailbox (SMTP/IMAP) accounts live on their own page */}
          <Link href="/helpdesk/settings/email"
            className="inline-flex items-center gap-2 rounded-[9px] px-3 py-2 text-[12.5px] font-semibold text-[#64748B] hover:bg-[#F6F7FB] hover:text-[#334155]">
            <Inbox size={15} /> Email accounts
          </Link>
        </nav>
        <div className="min-w-0 flex-1">{current.render()}</div>
      </div>
    </div>
  );
}

export default function HelpDeskSettings() {
  return (
    <Suspense fallback={<div className="py-20 text-center text-slate-400">Loading settings…</div>}>
      <SettingsInner />
    </Suspense>
  );
}
