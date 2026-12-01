"use client";

// /helpdesk/integrations/<section>: the Help Desk intake tools, one sub-page each.
import { useParams } from "next/navigation";
import { Plug } from "lucide-react";
import { ApiKeysPage, DirectorySync, WebhooksPage, intakeBase } from "../_intake";
import { PowerBiFeed } from "../_powerbi";
import { ApiReference } from "../_apiref";
import { NmsSetup } from "../_nms";
import { UnknownSubpage } from "../../_kit";

const PAGES: Record<string, () => JSX.Element> = {
  "api-keys": () => <ApiKeysPage />,
  "api-reference": () => <ApiReference />,
  webhooks: () => <WebhooksPage />,
  powerbi: () => <PowerBiFeed onKeyCreated={() => undefined} />,
  network: () => <NmsSetup base={intakeBase()} />,
  directory: () => <DirectorySync />,
};

export default function IntegrationsSubpage() {
  const { section } = useParams<{ section: string }>();
  const Page = PAGES[section];
  return Page ? <Page /> : <UnknownSubpage icon={Plug} home="/helpdesk/integrations/connectors" homeLabel="Open the connectors" />;
}
