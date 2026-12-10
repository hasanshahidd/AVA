'use client';

import React, { useState } from 'react';

// Brand logos vendored under /public/logos (no runtime CDN, no CSP concern), keyed by provider id:
// connectors/ = vendor files, si/ = Simple Icons (CC0, see logos/THIRD_PARTY_NOTICES.txt), root = the shared
// brand marks. Variants of one vendor (okta_directory, zoom_transcripts…) reuse the vendor's file. A vendor with
// no exact brand mark gets its initials rather than a look-alike.
const C = '/logos/connectors/', SI = '/logos/si/', L = '/logos/';
const LOGO_FILE: Record<string, string> = {
  okta: `${C}okta.svg`, okta_directory: `${C}okta.svg`, splunk: `${C}splunk.svg`, metasploit: `${C}metasploit.svg`,
  zoom: `${C}zoom.svg`, zoom_transcripts: `${C}zoom.svg`, crowdstrike: `${C}crowdstrike.png`,
  servicenow: `${C}servicenow.png`, servicenow_cmdb: `${C}servicenow.png`, censys: `${C}censys.png`,
  fireflies: `${C}fireflies.png`, sentinelone: `${C}sentinelone.png`, wazuh: `${C}wazuh.png`, qradar: `${C}qradar.png`,
  msteams: `${C}msteams.png`, msteams_transcripts: `${C}msteams.png`, office365: `${C}office365.png`,
  defender: `${C}defender.png`, core_impact: `${C}core_impact.png`, halo_itsm: `${C}halo_itsm.png`,
  entra: `${C}entra.png`, entra_directory: `${C}entra.png`, shodan: `${C}shodan.png`,
  securitytrails: `${C}securitytrails.png`, bmc_remedy: `${C}bmc_remedy.png`, bmc_helix_cmdb: `${C}bmc_remedy.png`,
  auth0: `${SI}auth0.svg`, auth0_directory: `${SI}auth0.svg`, bitdefender_gravityzone: `${SI}bitdefender.svg`,
  broadcom_cmdb: `${SI}broadcom.svg`, broadcom_service_desk: `${SI}broadcom.svg`, bugcrowd: `${SI}bugcrowd.svg`,
  burp_enterprise: `${SI}burpsuite.svg`, cortex_xdr: `${L}paloaltonetworks.svg`, datadog_siem: `${L}datadog.svg`,
  elastic_security: `${SI}elastic.svg`, google_directory: `${SI}google.svg`, google_workspace: `${SI}google.svg`,
  google_meet: `${SI}googlemeet.svg`, graylog: `${SI}graylog.svg`, hackerone: `${SI}hackerone.svg`,
  jira_service_management: `${SI}jira.svg`, keycloak: `${SI}keycloak.svg`, keycloak_directory: `${SI}keycloak.svg`,
  mattermost: `${SI}mattermost.svg`, rocketchat: `${SI}rocketdotchat.svg`, sentinel: `${L}microsoft.svg`,
  sumo_logic: `${SI}sumologic.svg`, trend_vision_one: `${SI}trendmicro.svg`,
  virustotal: `${SI}virustotal.svg`, webex: `${SI}webex.svg`, webex_transcripts: `${SI}webex.svg`,
  zendesk: `${SI}zendesk.svg`, zulip: `${SI}zulip.svg`,
};

/** Two-letter mark from the label: "Sophos Central" -> "SC", "Zendesk" -> "ZE". */
export function monogram(label: string): string {
  const words = label.replace(/[^A-Za-z0-9 ]/g, ' ').split(/\s+/).filter(Boolean);
  if (words.length > 1) return (words[0][0] + words[1][0]).toUpperCase();
  return (words[0] || '?').slice(0, 2).toUpperCase();
}

/** The vendor's logo when bundled, otherwise its initials, never a broken image. */
export function ConnectorLogo({ provider, label, size = 36 }: { provider: string; label: string; size?: number }) {
  const [failed, setFailed] = useState(false);
  const file = LOGO_FILE[provider];
  return (
    <span style={{ width: size, height: size }} title={label}
      className="grid shrink-0 place-items-center overflow-hidden rounded-lg border border-slate-200 bg-white">
      {file && !failed ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={file} alt="" style={{ width: size * 0.56, height: size * 0.56 }}
          className="object-contain" onError={() => setFailed(true)} />
      ) : (
        <span aria-hidden className="font-semibold text-[#005B96]" style={{ fontSize: Math.round(size * 0.33) }}>{monogram(label)}</span>
      )}
    </span>
  );
}
