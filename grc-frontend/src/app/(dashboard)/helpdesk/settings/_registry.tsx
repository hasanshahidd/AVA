"use client";

/**
 * Settings tabs (r15): which editor each tab renders (the tab key is the old sub-page key, so old links map 1:1),
 * and the icon of each page in the left sub-nav. Pages, tabs and descriptions are in ../_subpages.ts.
 */
import type { LucideIcon } from "lucide-react";
import { Settings, Timer, Users, ListChecks, Inbox, FileText, Sparkles, Megaphone } from "lucide-react";
import {
  GeneralSection, AgentStatusesSection, TicketTypesSection,
  PrioritiesSection, FeedbackSection, SlaSection,
} from "./_sections";
import { TemplatesSection } from "./_templates";
import { TicketStatusesSection } from "./_statuses";
import { CustomFieldsSection } from "./_custom_fields";
import { RcaSettingsSection } from "./_rca";
import { AiAssistSettingsSection, AiProviderLine } from "./_ai_assist";
import { TagsSection } from "./_tags";
import { EmailTabs } from "./_mail_rules";
import { ChannelPostsSection } from "./_channel_posts";
import { SlaTargetsSection } from "./_sla_targets";
import { OlaTargetsSection } from "./_ola_targets";
import { HolidayListsSection } from "./_holidays";
import { SlaKpis } from "./_sla_kpis";
import ApprovalChains from "../admin/approvals/_page";
import EscalationRules from "../admin/escalations/_page";
import Channels from "../admin/channels/_page";
import AgentsPage from "../agents/page";
import TeamsPage from "../teams/_page";
import { GOVERNANCE_PAGES } from "../admin/governance/_tabs";
import { EmailAccountsSection } from "./_email_accounts";
import { AnnouncementsSection } from "./_announcements";
import { VirtualAgentSection, WidgetSection } from "./_virtual_agent";

export const SETTINGS_TABS_UI: Record<string, () => JSX.Element> = {
  ...GOVERNANCE_PAGES, // priority matrix, CAB, change types, risk matrix, transitions, categories, KPIs, departments, roles, support groups
  email: () => <EmailAccountsSection />,
  announcements: () => <AnnouncementsSection />,
  "virtual-agent": () => <VirtualAgentSection />, // r18
  widget: () => <WidgetSection />, // r18
  general: () => <GeneralSection />,
  "email-rules": () => <EmailTabs />,
  notifications: () => <ChannelPostsSection />,
  agents: () => <AgentsPage />, // r13: Agents & access lives only here (Settings → People); /helpdesk/agents still opens
  teams: () => <TeamsPage />, // r13: was /helpdesk/teams (redirects here)
  "agent-statuses": () => <AgentStatusesSection />,
  "ticket-statuses": () => <TicketStatusesSection />,
  "ticket-types": () => <TicketTypesSection />,
  priorities: () => <PrioritiesSection />,
  tags: () => <TagsSection />,
  templates: () => <TemplatesSection />,
  "custom-fields": () => <CustomFieldsSection />,
  sla: () => <div className="flex flex-col gap-4"><SlaKpis /><SlaSection /></div>,
  "sla-targets": () => <SlaTargetsSection />,
  ola: () => <OlaTargetsSection />, // r18: OLA targets per team and priority
  holidays: () => <HolidayListsSection />,
  feedback: () => <FeedbackSection />,
  features: () => <div className="flex flex-col gap-4"><AiProviderLine /><AiAssistSettingsSection /><RcaSettingsSection /></div>, // r15: was "rca"
  // rd-flows: moved in from Service Desk Admin (the old /helpdesk/admin/* links redirect here)
  "approval-chains": () => <ApprovalChains />,
  escalations: () => <EscalationRules />,
  whatsapp: () => <Channels />,
};

export const SETTINGS_ICONS: Record<string, LucideIcon> = {
  general: Settings, "service-levels": Timer, people: Users, approvals: ListChecks, channels: Inbox,
  tickets: FileText, ai: Sparkles, portal: Megaphone,
};
