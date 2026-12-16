# ServerKit and serverkit-templates audit

**16 December 2026** · [All 225 template IDs and upgrade candidates](2026-12-16-template-inventory.md) · [Traffic and Rust decision](#traffic-and-rust-decision) · [Release order](#release-order)

## Implementation follow-up

The findings below describe the original audit. This table records the changes prepared in ServerKit and serverkit-templates before promotion.

| Area | Implemented and checked locally | Release work |
|---|---|---|
| Database ownership | The combined catalog test kept 13 engines over two refreshes and downloaded no YAML on the second. Legacy installations retain their bindings and data defaults. Purge previews show dependencies. Detach preserves operator edits. | Review existing overrides, attachment conflicts and any legacy database whose running version differs from its recipe. Back up volumes before a migration. |
| Updates and startup | Updates stage the candidate files, verify readiness and check recovery of the earlier release and marker under injected failures. Unverified remote services can report degraded. Fresh SQLite and PostgreSQL 16 runs recorded revision 114. | Rehearse real restores for stateful updates. Record the images and architecture used for each rehearsal. A restored configuration cannot recover data modified by the new release. |
| Catalog | All 218 entries validated. All 216 Compose definitions rendered. The 114 shared definitions agree when parsed. The six historical engine collisions and two temporarily unavailable products stay protected. | Publish the compatible panel first. Follow `RELEASING.md` in serverkit-templates. Verify Jenkins, Snipe-IT and AdGuard on isolated hosts. MinIO and PostHog remain paused for new installs. |
| Traffic | The log replay counted 120,000 requests and all 12,000 errors in two reads. An isolated nginx trial verified observation, HTTP 429, HTTP 503 and exclusions. [Traffic protection](../TRAFFIC_PROTECTION.md) can be attached and removed per site. | Begin in Observe on one site. Check actual client IPs, coverage and critical journeys. Reuse numeric limits with a fresh preview per site. Fleet rollout and the small-VPS benchmark remain separate work. |

**Release order matters.** The reconciled panel includes upstream revision 113 and its WordPress model fields so revision 114 follows the published migration chain. Test the panel and registry together and publish the compatible panel first. Keep releases that change storage formats separate, especially Rallly, Joomla, Kimai and Monica. The original [upgrade queue](#3-upgrade-queue) also lists coordinated services whose compatibility and platform-specific image digests still need verification. Local image manifest checks were incomplete because of registry limits.

## Original findings

**Fix database classification before the next catalog sync.** A successful sync changed how an installed MySQL database would be treated during a later immediate purge. It also changed which engines the UI could see. Nothing was purged during this audit.

**Keep Flask, React and nginx.** Managed sites already go directly through nginx. The most useful new component is per-site overload protection with a preview of which requests it would affect. First make request accounting reliable enough to support that preview.

| Decision | Evidence | First action |
|---|---|---|
| Protect existing installs | Sync hid six database engines. Two simulated update failures left the old release incomplete. | [Preserve database identity and test recovery](#1-protect-data-and-make-rollbacks-complete) |
| Repair the published catalog | Five overnight failures despite valid Compose configurations. | [Triage failed images and startup](#fix-the-five-failures-observed-in-ci) |
| Schedule upgrades | Seven packages and 38 image references were outside policy. | [Split routine updates from migrations](#3-upgrade-queue) |
| Improve traffic handling | The log reader missed an entire burst of errors. | [Fix collection before enforcing limits](#correct-the-measurements-first) |

## What was checked

| Source | Audit baseline | Local work to preserve |
|---|---|---|
| ServerKit | [dev 1.11.53](https://github.com/jhd3197/ServerKit/commit/da4f0a0b18a7ad7d6aec632971655a75d6971ebe) and [main 1.11.51](https://github.com/jhd3197/ServerKit/commit/0248cab1b71cd414b09935427304c3cc76bd1d0a) | Local dev 1.11.43 at `e33dbe8b` is 6 commits ahead and 105 behind tracked dev. Four patches have equivalents upstream. Review the remaining frontend and backend changes separately. |
| serverkit-templates | [Published main](https://github.com/jhd3197/serverkit-templates/commit/43a5b556a6c3db6a38a930f6310c05d95a9d3114) and [dev](https://github.com/jhd3197/serverkit-templates/commit/ff1befba9216f9de4b21cf41b533f9b166322bbd) have no file differences. All 218 ID and SHA-256 pairs matched the [public index](https://serverkit.ai/templates/index.json). The served MySQL YAML also matched its digest. | Local dev at `8836574` is 2 ahead and 1 behind tracked dev. The SOAP change is published. Six app upgrades in `054d0f9` are local only. |

File references below use the audited dev snapshots. The main panel contains the same catalog, update and metrics code examined here. Counts describe definitions before extension visibility filters. No branches, deployments, running apps or production databases were changed.

## 1. Protect data and make rollbacks complete

### P0 · Catalog sync changes database identity

The panel bundles 121 app templates. The registry has 218. Of 114 shared IDs, 57 have the same parsed YAML, 49 lose resource requirements in the registry, six lose their engine definition, one changes the PHP default and one changes featured status. The remaining seven panel-only IDs are all engines. Registry-only IDs number 104.

An isolated replay used the real panel service, a temporary sync directory, fake HTTP backed by the published registry files, a synthetic MySQL install record and the Flask request helper. It returned **218 synced, zero unverified, no errors**, using 219 HTTP calls. Only the decision about volume removal was evaluated.

| Observation | Before sync | After sync |
|---|---|---|
| Recognized engine definitions | 13 | 7 |
| Installed MySQL recognized as an engine | Yes | No |
| Update offered for template 8.4 | None | 1.0, even though both default images are MySQL 8.4 |
| Immediate purge without an explicit volume choice | Keep volumes | Remove volumes |

**Affected IDs** are `influxdb`, `mariadb`, `meilisearch`, `mongodb`, `mysql` and `redis`. Registry MongoDB also defaults to image major 8 where the panel defaults to 7. The two PostgreSQL entries use separate IDs, `postgres` and `postgresql`, with different images and capabilities.

**Why it happens.** Browsing prefers local definitions. Explicit sync copies remote files into a system directory that outranks the bundle. Installed apps are classified from whatever YAML now wins. A later immediate purge uses that classification to choose a volume default. A lookup exception also defaults to removal. A normal move to the recycle bin preserves volumes. Later retention purges have a separate destructive default. Disabling the repository alone leaves already-synced files in place.

- [Sync and lookup order](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/template_catalog.py#L446-L649), [engine recognition](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/database_engine_service.py#L81-L143), [MySQL bundle](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/templates/mysql.yaml) and [registry definition](https://github.com/jhd3197/serverkit-templates/blob/43a5b556a6c3db6a38a930f6310c05d95a9d3114/templates/mysql.yaml).
- [Removal default](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/api/apps.py#L58-L76), [immediate purge](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/api/apps.py#L1438-L1445), [purge hook](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/application_restore.py#L142-L154) and [Compose call](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/docker_service.py#L1272-L1279). Docker documents which volumes [Compose can remove](https://docs.docker.com/reference/cli/docker/compose/down/).

**Until patched**, defer bulk sync and immediate purges for these installs. For panels already synced, inventory the six IDs, compare installed markers and effective definitions, verify restorable backups, and review overrides individually. Preserve operator customizations. Never bulk-delete the sync directory.

**First patch.** Protect bundled engine IDs from incompatible replacements. Store source, ID, revision, digest, normalized engine and data-retention policy at install time. Backfill old records from trusted historical definitions and local markers. Require an explicit data decision on ambiguous installs. Show consumers and affected volumes before any destructive action. Keep the retention policy explicit and separately tested.

**Release test.** Replay both catalogs together, twice, with all six installed. Preserve 13 engines, instance visibility, connection properties, bind/port mappings and volume decisions. Include missing registry, malformed override, stale synchronized file and intentional custom override cases. Test the purge decision with Docker mocked. The current [catalog test](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/tests/test_template_catalog_validation.py#L251-L280) only checks an engine block if the source declares one.

### P0 · A failed template update can leave the service down

The [non-slot update](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/template_service.py#L1477-L1574) preflights a candidate Compose file, then stops the stack before rendering its companion files. Fifteen registry templates ship files, including WordPress and Prometheus. The slot path also restores only Compose on the examined failures.

Two isolated fault injections against the update service, with Docker replaced by test doubles, reproduced distinct failures.

1. Failure writing the second file restored the old Compose file, left the first file changed and never called start.
2. Failure starting the candidate followed by a successful fallback returned `restored=True` while the installation marker still reported the new version.

Stage the complete candidate, including build inputs, mounts, environment and installation marker. Validate that exact tree. Preserve the previous release and image digests until readiness succeeds. On every failure after stop, restore the complete prior tree and verify the old service answers. Report recovery failure separately. For stateful upgrades, require a tested data migration and restore path before changing a volume's format. File rollback cannot reverse a database migration.

### P1 · Detach can erase operator edits

An isolated SQLite test set an existing `REDIS_URL`, attached Redis, edited the value again, then detached it. The key disappeared. [Attachment writes and cleanup](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/app_attachment_service.py#L211-L354) track key names. [Environment writes](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/env_service.py#L182-L231) commit separately. A later failure can leave partial state.

Preview conflicts, target the exact consumer service, preserve pre-existing references securely and record ownership plus the written revision. Detach only unchanged owned values. Group local writes in one transaction. Track and retry cleanup of external keys or data sources if provisioning fails. Test double attach, a failure halfway through provisioning, concurrent edits, detach while the provider is offline and reattachment without data loss.

## 2. Make the catalog dependable

### Fix the five failures observed in CI

Every registry checksum matched and **216 of 216 Compose definitions** passed local rendering and `docker compose config`. The two Git templates take another path. The [16 December nightly sweep](https://github.com/jhd3197/serverkit-templates/actions/runs/49718355540/job/153155560761) nevertheless recorded five errors.

| Template | Observed result | Next action |
|---|---|---|
| Jenkins | No manifest for `jenkins/jenkins:2.426-lts` | Resolve a supported [Jenkins LTS image](https://www.jenkins.io/doc/book/installing/docker/), pin the tested build, verify Java and plugins against a copied home volume. |
| Snipe-IT | No manifest for `lscr.io/linuxserver/snipe-it:latest` | Port to the [upstream image](https://snipe-it.readme.io/docs/docker) with its environment and persistence conventions. Test an existing database, uploads and app key. |
| MinIO | Registry required authorization for the pinned release | Recheck availability under the intended pull policy. Label unavailable to new users until verified. Preserve existing installs and offer a separately tested storage migration. |
| PostHog | Same authorization result for a different MinIO tag | Pause new installs. Its [maintenance hold](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/scripts/freshness-policy.yml#L100-L115) expired December 15. Decide whether to maintain the complete upstream stack or retire this listing with recovery documentation. |
| AdGuard Home | Image pulled, startup failed, report cut off before the cause | Retain the final error lines and Compose status. Recheck DNS port allocation in an isolated runner. A port conflict remains a hypothesis. |

The two authorization errors do not establish that the images were deleted. Show failure stage, last successful verification, platform and date in the catalog. Block new installs only on confirmed incompatibility, preserve management of existing deployments, and recheck transient failures.

### Make every install prove readiness

- **Install jobs.** [The plan](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/template_service.py#L775-L836) sleeps three seconds. [The runner](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/deployment_runner.py#L252-L267) records container status. [Finalization](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/deployment_job_service.py#L399-L462) can record a running app with an inaccessible port. Introduce starting, ready, degraded and failed outcomes. Require an explicit primary service, protocol, probe and timeout. Reuse [slot health checks](../SLOT_DEPLOYS.md) where applicable. Handle one-shot jobs separately. [Compose distinguishes running from ready](https://docs.docker.com/compose/how-tos/startup-order/).
- **Registry CI.** Only 44 of 216 Compose stacks declare a health check on any service. Of 199 eligible under the current static startup filters, 57 have neither an explicit service check nor an HTTP port the script recognizes. Some images supply their own checks. [The smoke test](https://github.com/jhd3197/serverkit-templates/blob/43a5b556a6c3db6a38a930f6310c05d95a9d3114/scripts/compose_check.py#L237-L320) counts even HTTP 500 as an answer and tries HTTP for HTTPS. Test the expected scheme and statuses, protocol-specific checks for databases, and actual app readiness. Select the least recently verified eligible stacks first. Keep host-integrated stacks in isolated runners.
- **Target and endpoint.** [The drawer](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/frontend/src/pages/Templates.jsx#L726-L787) estimates capacity on a selected server but omits it when creating AgentSite or God's Eye View from Git. [The endpoint](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/api/apps.py#L777-L798) clones locally. Disable the remote choice there until supported. For Compose, 14 registry definitions lack all three guessed port names. Declare the web endpoint explicitly, including Jaeger's `UI_PORT`. Suppress domain promises for non-web services.
- **First use.** 167 registry entries have top-level `post_install` guidance. The [detail response](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/api/templates.py#L105-L130) omits it. Surface safe, redacted setup instructions after verified startup. Keep display text separate from executable hooks.
- **Automation.** Template install and update already have an admin gate but read JWT-only identity in [templates.py](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/api/templates.py#L315-L319) at lines 318 and 522. Use the existing `get_current_user()` helper there. Test both supported authentication methods with the same role decisions. Leave intentionally JWT-only routes alone.

### Reduce work on every panel

1. **Give each template one owner.** Generate the offline subset and registry from common definitions, including normalized engine blocks and resource requirements. Preserve local overrides in their own directory. Where two different products share a name, use distinct IDs and migration aliases. Do not silently merge database volumes. Immich and SonarQube are examples where syncing loses a 4 GB estimate used by the capacity check.
2. **Separate template revisions from app versions.** The [registry generator](https://github.com/jhd3197/serverkit-templates/blob/43a5b556a6c3db6a38a930f6310c05d95a9d3114/scripts/generate_index.py#L61-L72) supports `revision`. None of the 218 entries uses it. [Update detection](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/template_service.py#L1348-L1371) compares versions for inequality. Track source, revision, YAML digest and resolved image digests separately. Distinguish a revised recipe, a product upgrade, a rollback and a source conflict. The published WordPress SOAP change kept version 7.1.4. Version equality alone misses that change.
3. **Make refresh incremental and consistent.** [Direct remote lookup](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/template_catalog.py#L519-L536) parses YAML without the index hash comparison used by sync. Use one verified loader for both. Compare ID, schema and digest before atomic writes. Keep last-good files. Report unverified third-party sources explicitly. Fetch changed files only with bounded concurrency in a background job. A repeat sync with no changes should use one index check per repo and zero YAML requests.
4. **Keep network calls out of listings.** In an isolated replay of [installed engine discovery](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/database_engine_service.py#L127-L144), 100 instances of the same remote-only Ollama template caused 100 mocked YAML requests and returned zero engines. Persist classification locally. Verify zero network calls with an unavailable registry and 100 installed apps.
5. **Make partial sync visible.** Sync can return success with an errors array. [The drawer](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/frontend/src/components/databases/EngineCatalogDrawer.jsx#L158-L170) reports success when the request resolves. Show updated, unchanged, conflicted, unverified and failed counts, plus retry for failed entries. Use one precedence rule for multiple repositories during browsing and sync.
6. **Align the two index formats.** I validated both indexes against the [registry JSON Schema](https://github.com/jhd3197/serverkit-templates/blob/43a5b556a6c3db6a38a930f6310c05d95a9d3114/schema/index.schema.json). The registry passed. The bundle produced 15 differences, covering 13 engine blocks, `generated_at` and the string `"1.0"` where the registry expects integer `1`. This is a publishing compatibility issue. The current panel accepts its own bundle. Define an additive registry format and adapter, preserve engine metadata, and include `kind` so remote Git entries get the right card before detail fetch. Test both old and new readers before changing the published index.

## 3. Upgrade queue

I ran the [dev freshness checker](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/scripts/check-freshness.py) on both template trees together, plus its normal Dockerfile, generated environment stack, Python and npm inputs. The [daily issue](https://github.com/jhd3197/ServerKit/issues/293) covers a different date and scope. The table below uses the December 16 rerun. The checker measures version age and support policy. Security and compatibility require separate checks.

| Input | Behind | Within policy | Held | Other |
|---|---:|---:|---:|---|
| Python | 4 | 28 | 0 | Direct requirements evaluated by the checker |
| npm | 3 | 37 | 3 | Lockfile versions |
| Images and embedded runtimes | 38 | 83 | 3 | 1 support warning, 1 unknown, 145 image references outside the checker's coverage |

The **38 image findings affect 32 different template IDs**. Twenty-nine findings apply to both catalogs, six to the registry alone and three to the panel alone. [The inventory](2026-12-16-template-inventory.md) lists each candidate next to the template. A checker target can skip required intermediate versions, omit the tag suffix or point to a release that the app has never supported.

| Batch | Proposed changes | Required evidence |
|---|---|---|
| Small panel updates | apispec 6.10.0 → 6.10.1, marshmallow 4.3.1 → 4.4.0, ESLint 9.39.2 → 9.39.5, React types 18.3.27 → 18.3.33 | Check schema generation and validation snapshots, lint, frontend tests and build. |
| Separate compatibility changes | SQLAlchemy 2.0.59 → 2.1.10, websockets 16.1.1 → 17.4, React Hooks lint plugin 5.2.0 → 6.1.1 | Exercise fresh installs and upgrades on SQLite and PostgreSQL, Python 3.11 and 3.13, relay reconnect and shutdown. Verify effective ESLint rules on a JSX file after changing the preset. Local `58001da4` already changes hook rules and `a511d017` tried newer backend versions. Port the useful parts individually. |
| Registry-only database work | Rallly on PostgreSQL 14, Joomla and Monica on MySQL 8.0, Kimai on MySQL 8.3 | Test a supported target with each app. PostgreSQL 14 [ended support November 12](https://www.postgresql.org/support/versioning/). Prepare dump/restore or pg_upgrade. Validate the [MySQL upgrade path](https://dev.mysql.com/doc/refman/8.4/en/upgrade-paths.html) through a compatible LTS release. Keep clean installs and existing volumes on separate upgrade paths. |
| Preserve local template work | Authentik, BookStack, GitLab Runner, Mattermost, Outline, WG-Easy | Review `054d0f9` against the current catalog, including required inputs, old config, keys and data. Reconcile the release tags again. Keep bundled copies in sync. |
| Coordinated releases | Plane's six images together, SigNoz and its collector together, both WordPress variants, Garage and its attachment integration, Meilisearch and its consumers | Boot with sample data, exercise an app operation, upgrade across the supported path, verify persisted data and rehearse recovery. |
| Explicit holds and unknowns | React 19 and companion packages, ClickHouse for Plausible and SigNoz, Meilisearch for LibreChat. Immich ML exceeded tag pagination. PostHog Redis has a support warning. | Keep the recorded February 15, 2027 compatibility reviews. Test runtime extensions before changing shared React. Query Immich's specific tag directly. Resolve the expired PostHog decision now. |

**Coverage gaps.** Of 346 registry Compose service image fields, 130 default to `:latest` across 117 stacks. The bundle has 32 such fields across 29 stacks. Neither set contains a digest pin in these fields. This is separate from template YAML checksums. Record resolved multi-architecture digests per release, start with databases and core dependencies, and automate reviewed refreshes. For unpinned applications, display the exact image that was deployed. The 145 unwatched references also include date-formatted or otherwise unrecognized tags, so treating every one as literally `:latest` would overcount.

Review generated proxy images alongside the catalog. [ProxyStackService](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/proxy_stack_service.py#L42-L47) uses Traefik v3.1 and Caddy 2.8, while the templates default to v3.7 and 2.7-alpine. Align supported lines and exercise both configuration generators. Extend the checker to cover code constants, nested build files and the public registry. Keep digest verification and a real startup test separate from version freshness.

## Traffic and Rust decision

**Where requests go.** In a host install, [nginx sends managed website traffic directly to the app port, PHP-FPM or static files](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/nginx/templates.py#L1-L124). The panel API and Socket.IO use Gunicorn and Flask. The [single panel worker](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/Dockerfile#L189-L193) owns in-memory agent state. Changing its language or increasing its worker count would leave slow site queries and PHP execution untouched. The panel and sites still compete for CPU, memory, disk and network on a small VPS.

ServerKit already has compression, fingerprinted asset caching, per-site micro-cache, cache locking, stale responses, WordPress login limits, PgBouncer, scheduled metrics and [A/B deployments](../SLOT_DEPLOYS.md). A/B deployments protect releases. Only one slot serves at a time. [The scaling decision](../HORIZONTAL_SCALING_SPEC.md) deliberately retired the replica controls. Preserve that simplicity until a workload proves it needs more.

### Correct the measurements first

| Evidence | Impact | Change |
|---|---|---|
| The [collector](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/request_metrics_service.py#L185-L218) reads the newest 16 MiB per file on a [60-second schedule](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/jobs/builtin_handlers.py#L601). | A synthetic 30,720,000-byte file held 120,000 requests of 256 bytes. The first 12,000 were HTTP 502. The reader skipped 13,943,040 bytes and counted 65,535 requests with **zero** errors. The operator could see a healthy graph during a failure. | Drain bounded chunks from the last committed offset. Keep per-app lag, dropped bytes, malformed count and coverage. Show partial and unknown intervals separately from true zero. Test rotation, truncation, restarts and sustained overload. |
| The [log format](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/nginx/templates.py#L322-L327) includes upstream time and host. The request parser discards upstream time. [Bandwidth accounting](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/bandwidth_service.py#L88-L112) expects the host at the start. | Two timed records with separate hosts and 512 response bytes each became a single unattributed 1,024-byte bucket, later assigned to the primary domain. | Share a backward-compatible parser. Attribute only to known app domains. Keep separate upstream and total histograms, handling retries and cache hits. Avoid storing raw query strings. |
| [Bottleneck hints](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/bottleneck_hints_service.py#L136-L158) compare 24-hour latency with current Docker CPU. Missing database CPU can satisfy the idle test. | A mocked busy app with no database sample produced the claim that the database was idle. | Compare aligned windows, require enough timed samples and label missing evidence. Reuse the [batched stats call](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/docker_service.py#L706-L722). Suppress confident diagnoses during gaps. |

The same Python rollup on the full in-memory fixture counted all 12,000 errors in **0.926, 0.895 and 0.936 seconds** on the Windows development machine, Python 3.11.7. These runs excluded reading, database persistence, other apps and actual HTTP serving. The measured loss came from the reader policy. A faster parser with that policy would still skip the same events. [The existing backlog test](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/tests/test_request_metrics.py#L191-L202) explicitly expects skipping. Replace that expectation with bounded catch-up and explicit coverage tests.

### The component worth building

**Offer “Protect from traffic spikes” on one service, then let operators reuse a proven policy across sites.** Imagine a shop launches a sale. Anonymous visitors request the same catalog pages while customers submit orders. The operator needs to see which traffic can wait, whether checkout is still responding, and how to undo a bad setting. This solves a recurring problem for tenants sharing a small host.

[Netflix Zuul](https://github.com/Netflix/zuul) is a gateway. The narrower idea that fits here comes from [Netflix concurrency-limits](https://github.com/Netflix/concurrency-limits). As requests slow down, more work accumulates even at the same arrival rate. For example, 100 requests per second taking 50 ms on average imply about five in progress. At two seconds, that becomes about 200. Limiting requests per second alone misses this change.

| Stage | What the operator gets | Implementation and safeguards |
|---|---|---|
| Observe | See the busiest traffic classes, upstream latency, cache outcomes, missed samples and how many requests a proposed limit would affect. | Use nginx [connection limits](https://nginx.org/en/docs/http/ngx_http_limit_conn_module.html) and [request limits](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html) in dry-run mode on supported hosts. Record decision status in a versioned log format. Use bounded route groups. Existing minute summaries cannot reconstruct in-flight requests. |
| Preview | Compare a site's normal baseline and a burst. See the config diff and which paths are excluded. | Start with one site and explicitly selected paths. Separate ordinary web requests from streaming, uploads and WebSockets. Review the current 86,400-second [nginx read timeout](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_read_timeout), which measures gaps between reads. Preserve existing WordPress limits and cache bypasses. Do not promise exact backend concurrency from a frontend limit. |
| Apply | Bound excess work on eligible routes. See admitted, delayed, rejected and failed requests separately. | Start with static, operator-approved limits. Use 429 for client quotas and 503 for site overload. Exclude checkout, authenticated flows, writes and webhooks from generic policies by default. Never automatically retry a write. Validate configuration, reload gracefully, verify a critical journey and roll back on regression. |
| Reuse | Apply a versioned profile first to one canary, then to batches. See per-site capability, outcome and undo. | Use deployment jobs and Doctor findings. Stop rollout on degraded critical paths or incomplete data. Detach restores the owned config only. An offline panel must leave nginx serving the last approved policy. |

This first version needs no additional always-on process. A policy can reduce overload at the cost of deliberately rejecting some traffic. Count successful critical requests and total rejected traffic together, so dropping requests cannot masquerade as a speed improvement. It cannot create more database capacity or guarantee checkout capacity without separate upstream resources.

### Borrow Prompture's capability model

ServerKit already has [seven attachment kinds](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/models/app_attachment.py#L24), [provider logic](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/app_attachment_service.py#L60-L120), [UI defaults](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/frontend/src/components/service-detail/AttachmentsCard.jsx#L17-L28), [Doctor extensions](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/plugins_sdk/doctor_sdk.py#L46-L56) and [recipe steps](https://github.com/jhd3197/ServerKit/blob/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/app/services/recipe_execution_service.py#L58-L96). The missing piece is one way to discover, preview, verify and undo a capability across those paths.

- **Discover.** Ask for a capability such as a cache. Return compatible providers, the selected one, resource cost, prerequisites, placement and reasons others cannot run. Check same-host connectivity, user grants and consumer compatibility before offering the action. An environment variable alone cannot make arbitrary app code use Redis.
- **Plan.** Show affected services, existing keys, network and disk changes, restart scope, failure modes and data retained on detach. Pin the plan to the chosen provider, target and configuration digest. Reject drift at apply time. Model traffic protection as a host configuration policy, so it needs no fake service container.
- **Apply and verify.** Reuse the job system and existing authorized handlers. Keep template declarations data-only. Record the actual provider and check reachability from the consumer. Distinguish configured, reachable and in use. Require explicit approval for switching a stateful provider or moving data.
- **Undo.** Use ownership checks, a compensating action for each external change and a visible cleanup queue. A failed detach should remain actionable. Share the capability response between the UI, CLI and recipes.

Two follow-ons reuse the same work. **Database connection protection** can recommend the existing PgBouncer attachment after observing connection pressure, then verify the consumer actually uses the pool. **Fleet upgrade rehearsal** can group apps by installed digest, run restore and readiness checks on a disposable copy, and report which instances can safely receive a template revision. Start with the latter for operators managing many stateful installs.

### When to reconsider Rust

| Option | Decision |
|---|---|
| Rewrite Flask or the panel | Defer. It would touch auth, jobs, migrations, Socket.IO and extensions without changing the managed-site request path. |
| Replace nginx with a Rust gateway | Defer. [Pingora](https://github.com/cloudflare/pingora) is worth evaluating only if required routing or real-time admission behavior cannot be expressed and verified with the existing proxy. Replacing TLS, caching and streaming behavior is a large compatibility commitment. |
| Optional collector | Best candidate if a measured limit remains. Compare bounded Python ingestion with a collector in the [existing Go agent](https://github.com/jhd3197/serverkit-agent) and a Rust prototype against identical fixtures. Use local, versioned aggregates with app ID, interval, sequence, coverage, counters and histograms. Keep one cursor owner, deduplicate replays and retain the Python fallback. Keep raw logs local. |

**Proposed experiment.** Use a disposable Linux host at the intended small-VPS size and a second larger host. Run the same pinned [serverkit-bench](https://github.com/jhd3197/serverkit-bench) app directly on loopback and through the managed vhost. Compare stock, corrected metrics, dry run and enforcement. Split static, indexed reads, controlled writes and CPU work. Run steady traffic, a short peak, a slow database, concurrent dashboards, a deploy and a noisy neighboring site. Repeat each cell three times after warm-up. Record hardware, TLS, cache state, data size, request mix and offered load.

Measure successful requests per second, p50/p95/p99, timeouts, rejections, panel latency, per-process CPU and memory, database waits, collector lag and lost events. Use [the existing runtime sampler](../METRICS.md) and a separate concurrent load generator. The sequential API profiler alone cannot establish throughput.

**Suggested decision gates.** At the chosen design load require complete accounting, no silent losses during rotation or restart, and recovery within two sample intervals after a burst. Reject a policy that reduces normal successful throughput by more than 5% or harms the critical route. Only prototype another language if profiling shows sustained collection CPU or memory pressure after correcting I/O and batching. Ship the optional collector only if it meets correctness and recovery tests and halves the constrained resource at equal load, with installation, update and removal tested on amd64 and arm64. These are starting budgets to validate with user workloads.

## Release order

| Order | Work | Acceptance |
|---|---|---|
| 1 · Before broad updates | Protect engine identity and volume defaults. Repair already-synced installs. Stage and recover complete updates. | Repeated sync preserves all engine decisions. Both injected failures recover a healthy prior release with consistent files. |
| 2 · Next maintenance release | Triage the five nightly failures, restore the 49 requirement blocks, make readiness and partial failures visible, fix attachment ownership. | A 500 or failed primary service cannot pass readiness. An edited environment value survives detach. |
| 3 · Next upgrade cycle | Reconcile the two local branches, test the seven package changes, publish compatible template revisions and documented data migrations. | Shared contracts pass against released and dev panels. No silent downgrades. A failed migration has a proven recovery path. |
| 4 · Traffic pilot | Correct metrics and attribution, then ship opt-in observation and a one-site trial. | Compare real accepted work, rejections and neighboring sites. Expand only after rollback works. Decide on a collector from measured data. |

**Maintenance housekeeping.** Point the registry badge, example URL and contribution instructions at the same branch as [RELEASING.md](https://github.com/jhd3197/serverkit-templates/blob/43a5b556a6c3db6a38a930f6310c05d95a9d3114/RELEASING.md). [README.md](https://github.com/jhd3197/serverkit-templates/blob/43a5b556a6c3db6a38a930f6310c05d95a9d3114/README.md) still names `master`. Refresh the panel roadmap's v1.7 heading. Regenerate dated measurements from reviewed builds. The [September snapshot](../measurements/repository.json) lists 118 templates and 1,212 core route declarations. The same counting function on audited dev returned 121 and 1,240. Route declarations are a maintenance inventory, never a throughput measure.

## Verification and limits

| Check | Result |
|---|---|
| Panel dev source, local Python 3.11.7 environment | 378 targeted tests passed, 83 warnings, covering templates, sync, caches, rendering, auto-domains, metrics, bandwidth, hints, attachments, pooling and freshness. |
| Registry with panel catalog tests | 4 passed, 1 intentionally skipped because it builds the bundled index. Registry validator reported 218 valid and no warnings. Five WordPress parity tests passed. |
| Registry Compose checks | Docker Compose v5.4.0 rendered and validated 216 configurations. Two Git sources excluded. Public nightly results supply manifest and limited startup evidence. The local SolidPing runtime check could not reach the Docker daemon from the sandbox. |
| Failure probes | Temporary test fixtures reproduced both rollback cases and detach behavior. The catalog replay mocked remote reads and evaluated the removal flag only. Log tests used generated records. These cases document defects outside the passing baseline. |

For a repeat audit, use isolated snapshots of both refs. Run `scripts/validate.py` and `scripts/compose_check.py` from the registry. Run the panel's `backend/tests/test_template_catalog_validation.py` first against the bundle and then with `SERVERKIT_TEMPLATES_DIR` and `SERVERKIT_TEMPLATES_INDEX` set to the registry paths. For the combined version check, place copies of each root-level YAML in a scratch directory with distinct filename prefixes, set `images.templates` in a temporary policy to that directory, and run `scripts/check-freshness.py --only python,npm,images --policy <copy> --json <output>` from the audited panel. Recheck candidates before release.

This was an engineering and upgrade audit. It did not include a live purge, production traffic, full application builds, exhaustive browser tests, a full dependency security review, or a clean install and data upgrade of each catalog entry. The coverage figures above describe the tests actually run.
