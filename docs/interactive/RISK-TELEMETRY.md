# Connector telemetry in the risk score

Owner requirement: "Connectors from the leading platforms: their data and telemetry go into the risk posture
score of each asset and into the overall score, and it will be custom."

- Code: `backend/grc/modules/risk_posture/telemetry.py` (reader, factors, score hook, roll-up) and
  `telemetry_router.py` (API). Tests: `backend/tests/test_risk_telemetry.py`.
- It is a **read-only consumer** of what connectors store. It does not touch providers, adapters, the
  registry or the sync code (owned by the Help Desk session).
- It maps by **category** and by a **normalised record shape**, never by provider name. A provider the Help
  Desk session adds to an existing category feeds the score with no change here. A brand-new category gets a
  generic "Alerts on the host" factor automatically (`telemetry.catalog()`), until someone gives it its own.

## 1. What each connector category stores today

Verified in `connectors/sync_runner.py`, `connectors/base.py` and the provider files on `idash/b` (28 Nov).

| Category | Providers registered | Stored where | Keyed how | Per-record fields stored |
|---|---|---|---|---|
| `siem` | Splunk, Wazuh, QRadar | `SyncHistory.sync_metadata.events[]` (one row per sync run; `SiemAdapter.run_sync`) | host name only | `id`, `severity`, `cves`, `host`, `rule` |
| `edr` | CrowdStrike, SentinelOne, Defender | same (`events[]`; the adapters subclass `SiemAdapter`) | host name only | same five fields |
| `identity` | Okta, Entra ID | same (`events[]`) | **nothing usable**: both adapters set `affected_host=None` | same five fields, `host` is null |
| `pentest` | Metasploit, Core Impact | `SyncHistory.sync_metadata.exploits[]` (`PenTestAdapter.run_sync`) | host name only | `id`, `host`, `cves`, `exploit` |
| `cmdb` | Broadcom CMDB | the asset itself: `ITAsset` identity fields, `source_system`, `platform_properties.cmdb.<provider> = {ci_id, ci_type}` (`_sync_cmdb` / `_apply_ci`) | serial, MAC, FQDN, host name, IP, name | CI id and type only. Owner, criticality, lifecycle and environment are **not** stored |
| `easm_source` | Shodan, Censys, SecurityTrails | nothing through the connector (it only holds the API key). The discovery collector writes `ITAsset.platform_properties.external_probe` | the asset | TLS, HTTPS, headers, email auth, `probed_at` |
| `vuln_scanner` | Nessus and others | `Vulnerability` + `VulnerabilityAssetLink` | asset link | **already the `vuln` dimension: not read here, so not counted twice** |
| `ticketing`, `collab`, `transcribe` | (various) | not asset telemetry | | not read |

Every connection also has `IntegrationConnection.last_sync_at / last_sync_status / last_sync_stats`
(`pushed / pulled / updated / closed / errors`): counts only, no per-asset data.

### Gaps in what is stored today (accepted by the Help Desk session, arriving on its `hd/gaps` branch)

1. **The event's IP and timestamp are dropped.** `SiemAdapter.run_sync` keeps only `id, severity, cves, host,
   rule`. `SecurityEvent.affected_ip` and `.timestamp` never reach the database. So a record's time is the sync
   run's `completed_at`, and an event with an IP but no host name cannot be matched.
2. **Identity events cannot be matched to an asset today.** Okta and Entra set `affected_host=None`; with the IP
   dropped (gap 1) the stored record has no identity at all. Identity factors therefore read "not measured" on
   real data until the providers store a host, IP or device id.
3. **EDR stores detections only.** No device inventory, so "agent missing / stale" and "isolated" cannot be
   derived. A host with no detections is "not measured", not "clean".
4. **CMDB stores no CI status, owner, criticality or environment.**

The Help Desk session accepted all four and will store them in exactly the shapes the reader expects
(section 2): SIEM event IP and timestamp; `affected_host` on Okta and Entra; `devices[].agent_status` and
`devices[].isolated` for EDR; `platform_properties.cmdb.<provider>.{status, owner, criticality, environment}`.
No code change is needed here when they land. A field a vendor does not expose stays `null`, and a null field
is "not measured": never safe, never bad (`test_a_null_field_is_not_measured_never_safe_or_bad`).

## 2. The normalised record

`telemetry.normalise_records()` reads **every list of objects** in `sync_metadata` (today `events` and
`exploits`) and folds well-known aliases into one shape:

| Field | Read from (first present) |
|---|---|
| `host` | `host`, `hostname`, `host_name`, `affected_host`, `target_host`, `device_name`, `computer_name` |
| `ip` | `ip`, `ip_address`, `affected_ip`, `target_ip` |
| `mac`, `serial` | `mac` / `mac_address`, `serial` / `serial_number` |
| `severity` | `severity` (lower-cased) |
| `title` | `rule`, `rule_name`, `exploit`, `exploit_name`, `title`, `name` |
| `id` | `id`, `source_id`, `source_event_id` |
| `observed_at` | `timestamp`, `observed_at`, `last_seen`; else the sync run's `completed_at` |
| `agent_status`, `isolated`, `mfa`, `privileged`, `user` | same names (not stored by any provider yet) |

A record pulled again by a later sync (same connection, list and id) is counted once, at its latest sighting.
Failed and running sync runs are skipped. At most the newest 2,000 runs within 365 days are read per request.

## 3. Matching a record to an inventory asset

`telemetry.match_asset()` calls the connector framework's own matcher, `sync_runner._match_ci_asset`
(serial, then MAC, then FQDN, then host name, then IP, then name; exact, case-insensitive). There is **no new
fuzzy matcher**: `srv01.corp.local` does not match an asset named `SRV01`. A `host` that is an IP address is
matched as an IP. Loopback and link-local addresses are never an identity (`service._is_groupable_ip`, the same
rule as the CIS room grouping). Records that match nothing are kept and reported as unmatched on the Telemetry
card; they are never silently dropped. Agent id and cloud id are not stored by any connector sync, so they are
not match keys.

## 4. Factors

Severity points: critical 10, high 5, medium 2, low 1, info 0; a factor is at its maximum (1.0) at 20 points.

| Category (default share, freshness) | Factor | Source field | Points (factor score 0-1) | Default weight in category (scaled to shares of 100 per connector) | Measurable on real data |
|---|---|---|---|---|---|
| EDR (30, 7 days) | Active detections | `events[].severity` | severity points / 20 | 60 | yes |
| | EDR agent missing or stale | `devices[].agent_status` | missing / stale / offline = 1, healthy = 0 | 25 | arrives with `hd/gaps` |
| | Host isolated by EDR | `devices[].isolated` | isolated = 1 | 15 | arrives with `hd/gaps` |
| SIEM (20, 7 days) | Alerts on the host | `events[].severity` | severity points / 20 | 100 | yes |
| Identity (15, 14 days) | Risky sign-ins to the host | `events[].severity` | severity points / 20 | 50 | arrives with `hd/gaps` |
| | Privileged accounts logging in | `events[].privileged` | 1 account = 0.5, 2 or more = 1 | 25 | not stored by any provider yet |
| | Sign-ins without MFA | `events[].mfa` | any = 1 | 25 | not stored by any provider yet |
| Penetration test (25, 90 days) | Confirmed-exploitable findings | `exploits[]` | any = 1 | 100 | yes |
| CMDB (10, 30 days) | Not registered in the CMDB | `asset.platform_properties.cmdb` | no CI = 1, registered = 0 | 60 | yes, once a CMDB connector has synced; internal hardware assets only |
| | Retired in the CMDB but still live | `...cmdb.<provider>.status` | retired / decommissioned = 1 | 40 | arrives with `hd/gaps` |
| EASM (10, 30 days, **off by default**) | Expired TLS certificate | `external_probe.tls_expired` | expired = 1 | 60 | yes |
| | Live service without HTTPS | `external_probe.https_available` | live and no HTTPS = 1 | 40 | yes |

EASM is off by default because the outside-in model already scores TLS and transport for external assets;
switching it on counts them twice, and the settings screen says so. CMDB owner / criticality / environment feed
asset value through the existing business-impact dimension once the CMDB sync writes them to the asset; they are
not a telemetry factor, so they cannot be counted twice.

## 5. Scoring

- Factor state: **measured** (fresh record or attribute), **stale** (only records older than the category's
  freshness window: shown with its last value, **not counted**), **not measured** (no record: never "safe"),
  **off** (tenant switched the factor or its category off).
- **Every level is a share of 100%.** Two levels, each with a running total on the settings page; Save is
  blocked unless each total is exactly 100 (a connector may also count nothing: total 0).
  - Level 1, connectors: every connector has its own bar. The CONNECTED connectors' bars add up to 100, in two
    separate groups: EASM connectors (they score external assets, i.e. websites, only) and every other connector
    (internal assets only). A connector that is not connected is shown greyed out and cannot be set or opened.
  - Level 2, inside one connector: its built-in checks plus the template fields ticked for it add up to 100.

  `connector score = sum(item share x item score) / ticked total` (0-1)
  `telemetry score = sum(connector bar x connector score) / sum(connector bar)` over **only the connectors of
  the asset's group that report this asset**

  So an asset seen by one connector alone is not watered down by the other connectors' bars: a confirmed exploit
  counts in full on a host only the pentest tool reports (owner rule: it must not look smaller because SIEM
  was given more share).
- **Telemetry is an uplift on top of the existing composite, never an average with it** (owner rule: adverse
  telemetry must never make an asset look less risky):

  `score = base + uplift`, `uplift = (100 - base) x telemetry score x (X / 100)`

  It takes a part of the headroom left to 100, so the result is capped at 100 and more or worse data from a
  type that already measures the asset never lowers a score. X ("connector data can add up to X% of the gap",
  default 20) is the most it can add, reached when the telemetry score is 1.
- The base dimensions, their weights, contributions and data quality are returned untouched. The uplift is
  `contributions.telemetry`, and each factor's `points` is its share of it; the factor points sum to the uplift.
- **No telemetry, stale only, nothing adverse, weight 0 or switched off -> the result is exactly the base
  result** (tests `test_defaults_leave_the_score_unchanged_without_telemetry`, `test_stale_only_...`).
- The overall posture rolls up from the per-asset scores as before (`compute_tenant_posture` calls the same
  scorer: mean, bands, worst-of-domain, "highest risk"). Those are all monotonic in the asset scores, so the
  overall score cannot fall because of adverse telemetry either.
- An asset with no base score but adverse telemetry is scored from a base of 0.
- "Why this score": `GET /risk-posture/asset/{id}` now carries `telemetry.factors[]`, one row per factor with
  `category`, `connector`, `connector_label`, `label`, `state`, `value`, `count`, `providers`, `provider_labels`,
  `connections`, `score`, `share`, `type_share`, `outscored_by` (set on a connector beaten by a higher one of its type),
  `telemetry_points` (its part of the telemetry score, x100), `points` (its part of the uplift), `last_seen`,
  `fresh_days`, `source`, `rule`.
- Not stored: the daily risk snapshot table has no telemetry column (`dim_*`), so history charts show the
  total only. Adding one needs a column, so it was left out.

## 6. Settings

Stored in `Tenant.settings['risk_telemetry']`, the same per-tenant settings store the risk model already
reads for the room-scan criticality weights (`composite_weights`). No migration, no manual ALTER on production.

```json
{ "version": 2, "enabled": true, "weight": 20,
  "categories": { "edr": { "share": 30, "fresh_days": 7,
                           "sources": { "defender": { "items": {
                               "detections": { "enabled": true, "share": 60 },
                               "defender__aad_joined": { "enabled": true, "share": 40, "rule": { "when": false } } } } } } } }
```

A source is a connector (its registry key). CAIVA's own readings (agent, AI discovery, external probe) are not connector
data and are not scored here.
An item is a built-in check or a template field (`<provider>__<field>`, optional `rule`; no rule = the field's own
scoring). Validation (`validate_config`): shares 0-100, `fresh_days` 1-365, unknown keys rejected (422); on save,
each connector's ticked shares add up to 100 (or 0) and the types on the page add up to 100.

A config saved in the old shape (no `version`) still loads: `convert_old` turns each type weight into its share,
each factor weight x the old per-connector weight into an item share normalised to 100, keeps ticked fields and
their rules, and scales X by 20/30. The old per-connector weight is gone: it scaled every item of a connector alike,
which a share of 100 already covers.

| Endpoint | Does | Permission |
|---|---|---|
| `GET /risk-posture/telemetry/summary` | the Telemetry card: categories, totals, drivers, per-asset rows, records | `erm:risks:view` (router gate); owner-scoped like the dashboard |
| `GET /risk-posture/telemetry/config` | config, defaults (rescaled to the types shown), `types` (only added connectors), `migrated`, `can_edit` | `erm:risks:view` |
| `PUT /risk-posture/telemetry/config` | save; audited with before / after (`risk_telemetry_weights`) | Administrator role, the same rule as `PUT /risk-posture/weights` |
| `POST /risk-posture/telemetry/preview` | current vs proposed score for up to 10 assets; saves nothing | `erm:risks:view` |

## 7. Local fixture

`backend/scripts/load_telemetry_fixture.py` (see its header). It calls no external service, builds each
payload through the real `run_sync()` of the connector base classes, writes only tagged, inactive connections
and their sync runs, never edits an asset, and has `--remove`.

Note: the fixture's identity record carries a host name. The base class allows that, but Okta and Entra do not
fill it today (gap 2); it is there to show the stale state, not to claim identity matching works on real data.
