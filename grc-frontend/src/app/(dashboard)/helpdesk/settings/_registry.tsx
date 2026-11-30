"use client";

/**
 * Settings sub-pages: which component each /helpdesk/settings/<section> renders, and the icon it
 * shows in the left sub-nav. The nav itself (order, groups, cross-links to Governance) is in
 * ../_subpages.ts. /helpdesk/settings/email is its own folder (the mailbox accounts page).
 */
import type { LucideIcon } from "lucide-react";
import {
  Settings, UserCog, CircleDot, ListChecks, Tag, Flag, FileText, Timer, Star, Mail, Inbox, BellRing,
  Layers, Network, Building2, Users, CalendarDays, Gauge, Sparkles, Tags,
} from "lucide-react";
import {
  GeneralSection, AgentStatusesSection, TicketTypesSection,
  PrioritiesSection, FeedbackSection, SlaSection,
} from "./_sections";
import { TemplatesSection } from "./_templates";
import { TicketStatusesSection } from "./_statuses";
import { CustomFieldsSection } from "./_custom_fields";
import { RcaSettingsSection } from "./_rca";
import { AiAssistSettingsSection } from "./_ai_assist";
import { TagsSection } from "./_tags";
import { EmailTabs } from "./_mail_rules";
import { ChannelPostsSection } from "./_channel_posts";
import { SlaTargetsSection } from "./_sla_targets";
import { HolidayListsSection } from "./_holidays";
import { SlaKpis } from "./_sla_kpis";
import ApprovalChains from "../admin/approvals/_page";
import EscalationRules from "../admin/escalations/_page";
import Channels from "../admin/channels/_page";
import AgentsPage from "../agents/page";
import TeamsPage from "../teams/_page";

export const SETTINGS_PAGES: Record<string, () => JSX.Element> = {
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
  holidays: () => <HolidayListsSection />,
  feedback: () => <FeedbackSection />,
  rca: () => <div className="flex flex-col gap-4"><RcaSettingsSection /><AiAssistSettingsSection /></div>,
  // rd-flows: moved in from Service Desk Admin (the old /helpdesk/admin/* links redirect here)
  "approval-chains": () => <ApprovalChains />,
  escalations: () => <EscalationRules />,
  whatsapp: () => <Channels />,
};

export const SETTINGS_ICONS: Record<string, LucideIcon> = {
  general: Settings, email: Inbox, "email-rules": Mail, notifications: BellRing, agents: UserCog,
  "agent-statuses": CircleDot, departments: Building2, "ticket-statuses": ListChecks, "ticket-types": Tag,
  priorities: Flag, "priority-matrix": Layers, categories: Network, tags: Tags, templates: FileText,
  "custom-fields": FileText, sla: Timer, "sla-targets": Gauge, holidays: CalendarDays, "support-groups": Users,
  feedback: Star, rca: Sparkles, roles: UserCog, cab: Users, transitions: ListChecks, "change-types": Tag, "risk-matrix": Gauge,
  kpis: Gauge, "approval-chains": ListChecks, escalations: BellRing, whatsapp: Inbox, teams: Users,
};
