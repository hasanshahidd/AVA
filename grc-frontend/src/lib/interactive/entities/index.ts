/**
 * The entity registry. Every entity is already registered here — implement yours by editing ITS OWN
 * file in this folder; this file should not need to change (no merge fights between module agents).
 */
import type { EntityDef, EntityKey } from './types';
import advisories from './advisories';
import agents from './agents';
import assetFindings from './assetFindings';
import assets from './assets';
import cisRules from './cisRules';
import connectors from './connectors';
import findings from './findings';
import hosts from './hosts';
import packages from './packages';
import pentestFindings from './pentestFindings';
import pentestRuns from './pentestRuns';
import reports from './reports';
import riskAssets from './riskAssets';
import scannerFindings from './scannerFindings';
import services from './services';
import users from './users';
import { cisAssets, cisResults } from './cis';
import assetChanges from './assetChanges';
import critAssessments from './critAssessments';
import discoveryObservations from './discoveryObservations';
import { telemetryAssets, telemetryRecords } from './telemetry';
import searchResults from './searchResults';
import scoreGaps from './scoreGaps';
import tickets from './tickets';
import aiCalls from './aiCalls';

export const ENTITIES: Record<EntityKey, EntityDef> = {
  findings, assets, hosts, riskAssets, pentestRuns, pentestFindings, advisories, agents, connectors, reports,
  packages, services, cisRules, users, assetFindings,
  cisAssets, cisResults, assetChanges, critAssessments, discoveryObservations, scannerFindings,
  telemetryAssets, telemetryRecords, searchResults, scoreGaps, tickets, aiCalls,
};

export const getEntity = (key: string): EntityDef | undefined => (ENTITIES as Record<string, EntityDef>)[key];

export * from './types';
export { chipsFor, multiKeysOf, registerUrl, titleFor, valueLabel, type Chip } from './describe';
