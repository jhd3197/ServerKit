# ServerKit v1.12.0 review

**21 December 2026 UTC** · [Decision](#decision) · [Recovery](#recovery) · [Upgrades](#upgrades) · [Catalog](#catalog) · [Security](#security) · [Product](#product) · [Competition](#competition) · [Delivery plan](#delivery-plan) · [Evidence](#evidence)

## Implementation follow-up

The findings below describe the 1.12.0 baseline. This table tracks changes made
after the review. A passing fixture verifies the named case only.

| Area | Implemented and tested | Still needs evidence |
|---|---|---|
| Recovery | [Safety checks](../../backend/tests/test_restore_safety.py) and [promotion fixtures](../../backend/tests/test_promotion_safety.py) cover incomplete artifacts and preserving orders. [Protection controls](../BACKUP_PROTECTION.md) connect scheduled and manual drills, proof and offsite retry. [Encrypted round trips](../../backend/tests/test_database_backup_roundtrip_docker.py) passed on isolated MySQL 8.4 and PostgreSQL 16 databases. Each restored the pre-change row into a new database while preserving the newer source row. | The real browser rehearsal below covers a local application archive. Restore a remote copy on a second host. Scheduled, incremental and WordPress drills still require local artifacts. |
| Host upgrades | All 91 Linux updater fixtures passed, including a final write at shutdown and a failed stop. The [first candidate](https://github.com/jhd3197/ServerKit/actions/runs/50732086465/job/156548082186) upgraded 1.12.0 to 1.12.1-dev.c318d7a with SQLite UUIDs, revision 114 and health intact. [PostgreSQL 16](../../backend/tests/test_real_postgres_migration_docker.py) separately passed 113 to 114, dump recovery, re-upgrade and job consumption with both reference types. | The PostgreSQL test replays migrations using the current checkout. Verify a deployed application's behavior during a shared database upgrade. |
| Traffic protection | [Policy windows](../TRAFFIC_PROTECTION.md#reading-a-comparison) compare equal closed minutes after successful activations. Unit and browser tests used synthetic traffic records at desktop and mobile widths. | Measure on a small host under a representative workload before recommending enforcement. |
| Agent | [Packaging PR](https://github.com/jhd3197/serverkit-agent/pull/7) built the four binary archives and all six installers. The incomplete 1.4.0 tag was retained. | Check the [published asset set](https://github.com/jhd3197/serverkit-agent/releases) and record the installed source commit. |
| Catalog | The [21 December rotation](https://github.com/jhd3197/serverkit-templates/actions/runs/50728320826) passed all six starts, bringing the five-day sample to 26 of 30. The [first rerun](https://github.com/jhd3197/serverkit-templates/actions/runs/50730874006) passed three repairs. Baserow revision 3 passed its own backend health check after 252 seconds locally. The [second rerun](https://github.com/jhd3197/serverkit-templates/actions/runs/50732725272) records the four products together. | Keep Authelia migration manual. Verify existing deployments with their own settings, storage and identity providers. |
| Operator experience | [Setup checks](../../frontend/src/utils/__tests__/setupProgress.test.mjs) cover fleet IDs, intent, HTTP, TLS and restore proof. Progress is local to this browser, user and workspace. [Preview states](../../frontend/src/components/previews/__tests__/previewStatus.test.mjs) cover progress and failures. Admins can reopen retained jobs for new queued requests, including webhooks. Rollback confirmations explain which resources will change. | Measure completion on real installations. Earlier uncorrelated jobs cannot be linked reliably. |
| Build size | [Updated inventory](../METRICS.md) measures 742,601 linked gzip bytes and 3,874,741 across all code assets. Linked code grew by 1,409 bytes (0.19%) from the 16 December snapshot. | Measure user timing and cache behavior on the target host. |
| Performance | A Go service, a named Rust crate and a Rust project with multiple binaries passed [real Docker build and HTTP checks](../../backend/tests/test_real_buildpack_docker.py) on Linux amd64. The [measurement protocol](../METRICS.md) now covers filesystem use and device I/O. | Run the small-host protocol with a neighboring app. Publish measurements only after collecting them. |

Before promotion, check the release workflows for the candidate commit, review
the [upgrade notes](../../CHANGELOG.md#upgrade-notes) and reconcile private reports
in the maintainer queue. Keep report details and correspondence out of this file.

### Additional rehearsals

- **Panel update.** The [candidate build](https://github.com/jhd3197/ServerKit/actions/runs/50733200285) passed the 1.12.0 to 1.12.1 tarball upgrade including a login before and after cutover. The candidate tarball at `a8869254` had SHA-256 `4ba4900a95c199f7fd8e9424a5893688c2a7d6021ca12fe7245fe858c0a4311b`. The separate [online updater job](https://github.com/jhd3197/ServerKit/actions/runs/50733195780/job/156551598334) failed to resolve the latest release. The updater now tries the public redirect first and falls back to the release API. The live lookup returned v1.12.0. Linux fixtures passed all 91 cases.
- **Offsite recovery.** A local SeaweedFS 3.85 store received an archive and manifest. After the sender and its files were removed, fresh receivers with empty scratch space and independent SQLite databases used the stored object key and checksums. A corrupted copy of the same length failed the drill. The intact copy restored three files totaling 131,106 bytes. All three hashes matched before cleanup. The test supplied a loopback boto3 client at the storage boundary. This verifies the single-archive path. Cloud configuration, a physically separate host, multipart transfers and incremental recovery remain separate checks.
- **Catalog startup.** The [four-product Linux run](https://github.com/jhd3197/serverkit-templates/actions/runs/50732725272/job/156550128942) passed on `97c043c9`. Authelia, Chroma and Documenso were ready in 6.1 seconds each. Baserow finished in 153 seconds. The local Baserow run also checked the health API because a UI redirect alone can precede the end of database initialization.
- **Browser to worker.** Two simultaneous reads on the first visit to Protection returned a duplicate-policy error on four of six fresh service pages. After [the fix](../../backend/tests/test_backup_protection.py), all 24 first reads for 12 fresh services succeeded without retries. In the built UI, a test operator selected **Back up now** and **Run drill now**. A real Linux worker completed both jobs. All three files (65,574 bytes) matched the original hashes. The originals were unchanged and the scratch copy was removed. After a hard refresh the badge read **Passed**.
- **Authelia upgrade.** A manual 4.39.27 to 4.39.28 migration on Linux amd64 copied all five files from the stopped installation into the new volume layout. Custom settings and SQLite data survived. A synthetic login passed before migration, after migration and after restart. The three successful login records were retained. This exercise covered one SQLite setup without MFA or live traffic.
- **WordPress.** On a disposable WordPress 7.2 site, Two Factor 0.17.0 reported zero, one and then two enrolled administrators out of two. An enrolled subscriber did not change the count. On two separate sites running MySQL 8.4, a database promotion updated the title and post, preserved a newer order in an excluded fixture table and cleared a selected log table. Database rollback recovered the original values without modifying staging. A separate run with an unusable snapshot directory stopped before changing either site. The order table was synthetic. Run a separate WooCommerce pilot before relying on this for a store.

### Follow-up on the scheduled checks

The [21 December compatibility run](https://github.com/jhd3197/ServerKit/actions/runs/50743992410)
completed with 48 of 52 checks passing. Debian 12 failed the all-Docker detection
test. With an early match, the reader could close the pipe before Docker
finished writing. In a local regression test this returned a failure even
though the backend was present. The updater now reads the entire list and
preserves errors from Docker. All 93 updater cases and a separate Debian 12
container quick run passed. The original run did not capture the pipe status.

Three provisioning probes still need separate follow-up. Manjaro reported a
package file conflict. The SLES 15 proxy lacked a C++ compiler and openSUSE
Tumbleweed failed a native build. The suite deliberately builds gevent from
source to test compiler support, although the panel no longer requires it.
These probes alone do not establish the outcome of a full panel installation.

The [daily report](https://github.com/jhd3197/ServerKit/actions/runs/50746435137)
could not evaluate the Immich machine-learning image. The registry served
236,263 distinct tags across 237 pages. The checker now allows up to 400
pages for that image and keeps the 100-page limit elsewhere. The live rerun
found the pinned v3.4.1 and v4.0.0. That is one major version apart, below
the policy threshold of two. No image version changed.

## Decision

**Make the next maintenance release prove that operators can undo a change.** A site owner selecting “Create a safety backup first” reasonably expects the restore to stop if that backup fails. In a disposable test, the handler proceeded. A separate WordPress promotion test produced the same outcome. These deserve priority over adding more installers.

ServerKit's strongest opportunity is small teams managing a mix of existing WordPress/PHP sites and newer Git or Docker services. They can already [adopt a running site](../COEXISTENCE.md#adopt-in-place--a-site-that-already-runs-on-this-server), connect a repository, see a deploy log and check traffic. Make it easy to answer three questions for every site. What is running? Is it healthy? What can I recover, and when did that last work?

| Priority | Decision | Evidence today | Completion criterion |
|---|---|---|---|
| P0 | Stop restores and promotions when a requested safety backup fails | Both handlers advanced in isolated tests | Zero destructive calls after a failed or incomplete safety step |
| P0 | Correct restore proof, archive selection and remote-copy reporting | Missing drill wiring, partial recovery marked successful, metadata lost on reload | Restore a saved backup from the actual UI to a disposable target and verify expected content |
| P0 | Establish a distinct, traceable agent release and verify the panel upgrade path | Reused agent release, same-version green panel run, possible SQLite write gap | One version per artifact set, seeded previous-version upgrade with all acknowledged writes preserved |
| P0 | Triage incoming reports privately before release | A passing CI run covers only defined checks | Maintainer records affected builds, disposition, regression evidence and communication for each report |
| P1 | Repair catalog and fleet selection | Four observed startup check failures, two mismatched server selectors | Passing product-specific checks, online targets selectable in both views |
| P1 | Finish onboarding at a healthy, recoverable service | Creation and connection signals can leave work unfinished | Resume after interruption and show actual health, HTTPS and backup status |
| P2 | Deepen WordPress staging, PR previews and performance evidence | Competitive opportunity, no customer conversion data | Compare task success and elapsed time against the baseline below |

Here P0 means address before relying on the affected workflow or expanding rollout. It is a prioritization judgment, not a security severity rating. P1 is next-cycle work. P2 requires a pilot. No production incident, compromise or customer data loss was established.

**Until the fixes land**, verify an independent, recoverable copy of the target before restoring or promoting a live site. Check that the remote artifact exists, restore it to an isolated destination and confirm the application reads the expected data. Keep the original intact until the check succeeds. For a host upgrade, plan a quiet maintenance window and preserve a separately verified backup of panel state.

## Recovery

### 1. A failed safety backup must stop the operation

**Reproduced with mocked effects.** [RestoreDrawer](../../frontend/src/components/backups/RestoreDrawer.jsx#L62) defaults the safety option on. In [the restore worker](../../backend/app/services/backup_policy_service.py#L725-L758), a snapshot exception logs a warning and dispatch continues. With an exception injected and the actual application write replaced by a mock, the write was called once and the result was success.

The [WordPress 1.0.7 promotion route](https://github.com/jhd3197/serverkit-wordpress/blob/v1.0.7/backend/environment_pipeline.py#L390-L409) calls the panel service. With backup requested, a simulated unsuccessful export and a successful clone stub, [database promotion](../../backend/app/services/environment_pipeline_service.py#L847-L923) called the clone once and finished successfully without a snapshot ID. A return value indicating failure matters as much as a raised exception.

**Change.** Require a successful, readable, target-matched snapshot before the first overwrite. If it fails, end the job with the failed step, preserve the old state and offer retry. Any option to continue without one must be a separate, explicit choice. Recheck this on the [code path](../../backend/app/services/environment_pipeline_service.py#L666-L718) too.

**Prove it.** Cover exceptions, false results, missing artifacts, insufficient space and a target changed during the operation. Assert zero restore, clone or file-sync calls on failure. For a full promotion, interrupt the database step after files change. [Full promotion](../../backend/app/services/environment_pipeline_service.py#L1085-L1136) moves the two parts separately and [rollback](../../backend/app/services/environment_pipeline_service.py#L987-L1048) restores a database snapshot. Preserve the prior files too, or label the operation “Restore database only” and explain what remains changed. Include a store order placed after staging was created.

### 2. The drill controls and the recovery worker disagree

[Backup protection](../BACKUP_PROTECTION.md#L94-L124) describes on-demand and scheduled drills. I checked the core Flask testing app, called the normal [job registration function](../../backend/app/bootstrap/jobs.py#L1-L19) and inspected its runtime registrations. The ordinary backup and restore implementation exists. The following observations apply to the tested core configuration. An optional extension may add other routes.

| Check | Result | Required correction |
|---|---|---|
| [Run drill now](../../frontend/src/services/api/backupProtection.js#L46-L55) for an application or generic policy | No matching drill route in the test app | Expose the operation through the target's existing authorization policy. Hide unavailable actions until the provider is ready |
| Save weekly from the [schedule card](../../frontend/src/components/backups/ScheduleCard.jsx#L93-L104) | Calling the policy update with weekly left it off. [Editable fields](../../backend/app/services/backup_policy_service.py#L129-L158) omit the cadence | Validate, persist, reload and display the saved value |
| Check the registered worker kinds | `backup.drill.run`, `backup.drill.sweep` and `backup.offsite.verify` absent | Register through ordered bootstrap, seed schedules once, verify execution after restart |
| Directly call the drill handler on one surviving incremental file without a full backup | [Restore resolver](../../backend/app/services/backup_policy_service.py#L823-L858) refused the missing base. [Drill fallback](../../backend/app/services/backup_drill_service.py#L350-L404) extracted the last archive alone and awarded `drilled` | Share restore chain resolution and replay, reject incomplete chains and test deletion semantics |
| Simulate an unreadable file during sampling | One sampled, zero readable, one mismatch, still promoted by the [success path](../../backend/app/services/backup_drill_service.py#L277-L298) | A failed required read must fail proof. Compare expected file and table contents where known |

The last two results came from calling the service directly. They show what must be corrected **before** exposing that worker. They do not establish that a production operator received a false badge. A deliberately empty database can be valid. An unknown expected schema should be labeled unverified.

**Release test.** Use the UI to select weekly, reload, run now, watch the queue, restore to scratch, read seeded content, inspect scope and duration, and verify cleanup. Repeat with a missing middle archive, an offsite-only copy, no space and a missing WordPress database dump. Distinguish a files-only result from a complete site restore. Check the same status in Doctor, the backup list and notifications. Several related [scheduling](../../backend/tests/test_backup_drill_scheduling.py#L22), [container](../../backend/tests/test_backup_drill_docker.py#L47) and [offsite](../../backend/tests/test_backup_offsite.py#L44) tests were skipped in the release run.

### 3. A good local backup can hide a failed remote copy

**Reproduced.** With remote copy enabled, a simulated upload exception produced one attempted upload, a successful [policy job](../../backend/app/services/backup_policy_service.py#L555-L588) and a `backup.completed` event. Also check the [directory guard](../../backend/app/services/backup_policy_service.py#L466-L476) against the single-file paths produced by [database and file backups](../../backend/app/services/backup_policy_service.py#L407-L444). The [legacy schedule tests](../../backend/tests/test_backup_offsite_failure.py) exercise a different path.

Keep the working local artifact. Show separate **Local**, **Offsite** and **Last proven restore** results. Store the provider error, retry only the missing copy, and notify on failure and recovery. A retry must leave a single remote artifact with the expected content. Test a storage outage followed by retention and a restore on a fresh machine.

### 4. The global database snapshot loses its destination after reload

**Reproduced through listing and request serialization.** [Creation](../../backend/app/services/backup_service.py#L281-L296) includes database type and name. [Listing](../../backend/app/services/backup_service.py#L582-L592) returned neither for a temporary SQL gzip file and omitted an encrypted-suffix placeholder. [Backups](../../frontend/src/pages/Backups.jsx#L342-L356) passes those absent fields to [the API client](../../frontend/src/services/api/system.js#L542-L547). The serialized request omitted both fields required by [the restore API](../../backend/app/api/backups.py#L449-L463). A 400 is the expected result from that validation. No live restore request was issued.

Persist an artifact record with engine, source identity, endpoint reference, port, encryption and remote-copy status. Show a destination preview and allow a disposable target. For older archives with incomplete metadata ask for the destination explicitly. Do not infer a destructive target from the filename. Test create → refresh → restore → read for MySQL and PostgreSQL, including non-default ports, encrypted files and remote copies. This is distinct from the [earlier port fix](https://github.com/jhd3197/ServerKit/issues/296).

## Upgrades

### 5. Test an actual version transition

The [17 December job](https://github.com/jhd3197/ServerKit/actions/runs/49982612946/job/154067035043) failed while resolving the latest release. The following three nightly runs passed. The [20 December log](https://github.com/jhd3197/ServerKit/actions/runs/50585201331/job/156086828817) records a **1.12.0 baseline → v1.12.0 target → 1.12.0 healthy**. This is useful reinstall coverage. It leaves an older schema upgrade unproven.

The [nightly job](../../.github/workflows/scripts-nightly.yml#L148-L185) installs the latest release, can skip an unhealthy baseline, and forces [an updater that resolves latest again](../../scripts/update.sh#L2187-L2195). [Scripts CI](../../.github/workflows/scripts-ci.yml#L283-L332) already runs real installs and updates. The [release gate](../../.github/workflows/release.yml#L50-L74) deliberately omits that long workflow.

**Change.** Keep the reinstall check. Separately seed [v1.11.51](https://github.com/jhd3197/ServerKit/releases/tag/v1.11.51), the preceding stable release, and upgrade to the exact v1.12.0 artifact as a retrospective test. For future releases use the last stable tag and the [candidate tarball](../../.github/workflows/release-smoke.yml). Reject equal versions or a skipped baseline as evidence of an upgrade. Require expected revision, row counts, UUID bindings, a running sample app, a working login and a completed background job on SQLite and PostgreSQL 16. Attach the result to the tested artifact digest.

### 6. Close the SQLite write window

**Source review, pending a Linux rehearsal.** The [default database](../../install.sh#L1677) lives under the installation path. The [source](../../scripts/update.sh#L1316-L1339) and [tarball](../../scripts/update.sh#L1386-L1396) paths copy SQLite while the old backend is live. [Migration and optional build](../../scripts/update.sh#L2202-L2264) occur before stopping the old service and switching. A consistent snapshot can still omit writes acknowledged after its capture. No actual missing record was observed.

Stage everything independent of data first. Drain panel writers and jobs briefly, take the final consistent copy, migrate, switch, check health and resume writes while nginx keeps serving sites. In rehearsal, send uniquely numbered writes throughout and reconcile every acknowledged ID after success and forced rollback. For shared PostgreSQL, prove the old app can run against the new schema or rehearse controlled data recovery. [Switching application files](../../scripts/update.sh#L1570-L1605) does not undo an in-place database migration.

### 7. Make the agent version unambiguous

**Release records.** The [v1.3.0 tag](https://github.com/jhd3197/serverkit-agent/commit/511049bb4d1eb10d87d5fb3c32ee8d7833089c94) points at 26 October. The [4 November release workflow](https://github.com/jhd3197/serverkit-agent/actions/runs/41927916164/job/126919777089) ran 12 commits later and replaced all 11 existing assets, including the checksum list, on [that same release](https://github.com/jhd3197/serverkit-agent/releases/tag/v1.3.0). The [intervening changes](https://github.com/jhd3197/serverkit-agent/compare/v1.3.0...47497a62ccc6c1ea504ef58c1d02277b46a78e94) include permission levels and reliability changes. The [20 December panel job](https://github.com/jhd3197/ServerKit/actions/runs/50585201331/job/156086828927) still resolved v1.3.0.

A version string alone cannot distinguish those downloads. This is release traceability evidence. No artifact tampering was observed. Publish the reviewed build under a fresh version. Reject an existing tag or asset, build from the tagged commit, attach the source SHA and per-platform digests, then publish a completed draft with [immutable releases](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases). Give existing operators a supported update path even if their version label matches. Show reported build and effective permission level in fleet inventory. Align [agent guidance](../../SECURITY.md#L13-L17) with the separate agent version history.

## Catalog

### What changed since 16 December

The [prior audit's implementation follow-up](2026-12-16-serverkit-and-templates.md#implementation-follow-up) records fixes for engine identity, recovery of staged updates, attachment edits and log replay. It retained 13 engines after two syncs, validated 218 registry entries, rendered 216 Compose definitions and matched 114 shared definitions. These historical results supersede the original defect list for those paths. Render success alone does not prove a functioning app or a successful data migration.

The next four main-branch sweeps used the same [registry commit](https://github.com/jhd3197/serverkit-templates/commit/7a563c38333513f6c825a49963b5f2ac246eff94). **20 of 24 distinct attempted starts passed**. Each run covered six rotating starts and separately reported 47 startup exclusions. Excluded products include resource-heavy or host-integrated apps. They are neither passes nor failures. This selected sample cannot estimate a catalog-wide failure rate.

| Night and log | Starts passed | Observed outcome | Follow-up |
|---|---:|---|---|
| [17 Dec](https://github.com/jhd3197/serverkit-templates/actions/runs/49975728299/job/154044565610) | 6/6 | AdGuard Home responded with a redirect | Verify DNS behavior separately from HTTP reachability |
| [18 Dec](https://github.com/jhd3197/serverkit-templates/actions/runs/50224729356/job/154900398777) | 4/6 | Authelia restarted. Baserow exceeded 180 seconds but later showed healthy | Capture first failing initialization step. Measure Baserow cold start before changing its timeout |
| [19 Dec](https://github.com/jhd3197/serverkit-templates/actions/runs/50443178511/job/155644047548) | 5/6 | Chroma reported healthy but the requested root URL gave HTTP 404 | Validate the documented endpoint for the pinned version and perform a tiny functional read |
| [20 Dec](https://github.com/jhd3197/serverkit-templates/actions/runs/50580677965/job/156072913111) | 5/6 | Documenso was unhealthy with a healthy database | Capture application startup and migration results on an isolated runner and record the resolved image digest |

The 20 December log shows Jenkins and Snipe-IT manifest checks passing. Neither appears among these 24 starts. MinIO and PostHog remain paused for new installs. Preserve existing deployments and publish migration instructions. The [21 December sweep](https://github.com/jhd3197/serverkit-templates/actions/runs/50728320826) was in progress at the 04:30 UTC cutoff and is excluded from the totals.

**Product change.** Give catalog entries separate dated results for definition validation, image availability, last successful start, upgrade with existing data and recovery. Record architecture, provider, image digest and skip reason. Recheck changed definitions and previous failures immediately, then rotate through the rest. Route host-dependent checks to disposable hosts with the required capabilities. Every featured template should either pass its own readiness check for the current digest or show a visible limitation.

### Freshness is a maintenance queue

The [20 December freshness report](https://github.com/jhd3197/ServerKit/issues/293) lists **158 current, 23 behind, 8 held, 1 nearing end of support and 1 unresolved**. Separately, **49 image references were outside monitoring**. Of those, 31 float, 17 have unrecognized versions and one uses an unlisted registry. The [workflow](https://github.com/jhd3197/ServerKit/actions/runs/50592571958) successfully produced this report. Its green status says nothing about whether every item is current.

- The 23 are one Python dependency and 22 image references. Six belong to Plane, three to paused PostHog and two to SigNoz. Treat each coordinated stack as a unit. The count is not a vulnerability count.
- [Backend PR 310](https://github.com/jhd3197/ServerKit/pull/310) includes the flagged packaging update, along with socket and other library changes. [Frontend PR 309](https://github.com/jhd3197/ServerKit/pull/309) updates six packages. Both had passing relevant checks and were open at review time. Exercise reconnect, streamed logs, graph layout and the production extension loader before merging.
- Investigate the Immich machine-learning tag lookup that exhausted its page budget. Track paused PostHog separately from installable products. Review the dated React, lint and vendor holds in [the policy](../../scripts/freshness-policy.yml).
- Prioritize monitored, tested digests for featured and stateful apps. A floating tag can change while the catalog commit stays fixed. A replacement identifier alone offers no proof of backward compatibility.

## Security

This section covers public advisories, previously recorded remediation and existing defensive checks. Unpublished report details belong in the maintainers' private queue. A successful dependency check cannot settle an application report.

### Public advisory reconciliation

The [project advisory index](https://github.com/jhd3197/ServerKit/security/advisories) listed seven published records, six high and one moderate. The following versions are historical remediation references. **None of the seven published affected ranges includes v1.12.0**. That observation does not certify the release.

| Public record | Recorded remediation |
|---|---|
| [Legacy Workflow Builder](https://github.com/jhd3197/ServerKit/security/advisories/GHSA-595j-8jgq-mg99) | 1.7.33 |
| [Workspace creation](https://github.com/jhd3197/ServerKit/security/advisories/GHSA-r4q7-x795-vr4j) | 1.7.114. The [18 December NVD entry](https://nvd.nist.gov/vuln/detail/CVE-2026-32858) describes that earlier version range |
| [Git arguments](https://github.com/jhd3197/ServerKit/security/advisories/GHSA-8vx6-432p-h62q) | Advisory lists through 1.7.86 and no patched version. [Changelog](../../CHANGELOG.md#L601-L605) and the first stable tag containing [the fix](https://github.com/jhd3197/ServerKit/commit/9fb0a6cab5ca4077eaf58581be244cb46aab79b4) point to 1.7.91. Reconcile the advisory field |
| [Deployment logs](https://github.com/jhd3197/ServerKit/security/advisories/GHSA-6w78-q5vm-rfmh) | 1.7.80 |
| [File Manager protected data](https://github.com/jhd3197/ServerKit/security/advisories/GHSA-rm3m-9mvw-68fh) | 1.7.77 |
| [Postfix installation](https://github.com/jhd3197/ServerKit/security/advisories/GHSA-mc93-rc3x-fpgq) | 1.7.68 |
| [File Manager write permissions](https://github.com/jhd3197/ServerKit/security/advisories/GHSA-4wqh-7f4f-5qmx) | 1.7.68 |

### Existing controls and limits

| Evidence | Interpretation and action |
|---|---|
| [September review](../reviews/2026-09-05-serverkit-review.md) and [remediation](../reviews/2026-09-05-remediation.md) | Authentication, scoped keys, session revocation, socket isolation and AI controls have a recorded remediation pass. Its final implementation commit is in the release ancestry. Preserve regression checks and separately track aggregate AI spend and third-party tool policies |
| [16 December security workflow](https://github.com/jhd3197/ServerKit/actions/runs/49742847896) | On the pre-version-bump source, the Python requirements and test harness reported no known advisories. The production npm lock reported zero. Bandit passed its high-severity, high-confidence gate with [two explicit legacy FTP exceptions](../../scripts/security/bandit-exceptions.json). Assign a review date and a migration owner. Safety is advisory only |
| [Release frontend job](https://github.com/jhd3197/ServerKit/actions/runs/49744366814/job/153240398431) | Full dependency installation reported one moderate item. The production-only check used a different scope. Recover the exact package, path and date from the corresponding report before classifying impact. A count alone cannot identify the package |
| [Authorization checks](../../backend/tests/test_route_authz_static.py), [route sweep](../../backend/tests/test_route_authz_sweep.py) and [decorator boundaries](../../backend/tests/test_auth_decorator_boundaries.py) | Release logs show 3, 88 and 5 passes respectively. Preserve explicit role and ownership checks, scoped API-key semantics and the intentional JWT-only boundary. New workflows need their own actor, workspace and resource tests |
| [Browser session policy](../../SECURITY.md#known-limitations) and [client](../../frontend/src/services/api/client.js#L92-L103) | The documented browser-storage limitation remains. Design a staged move to Secure, HttpOnly cookies with deliberate SameSite and CSRF protection. Include cross-origin deployments, refresh, logout, Socket.IO, existing API clients and a migration plan. See [OWASP session guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) and [CSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html) |
| [Extension trust model](../../SECURITY.md#extension-trust-model) | Signatures help identify the package. Extensions still run in the panel process. Show version, publisher, signature, privilege scope and changes before updates. Offer managed installations a signed-publisher policy and pilot process isolation for third-party work |
| [Reporting policy](../../SECURITY.md#reporting-a-vulnerability) | Track acknowledgement, named owner, version evidence, fix release and coordinated disclosure for every report. Reconcile branch, tag and distribution date before marking a report complete. Use [GitHub's advisory process](https://docs.github.com/en/code-security/concepts/vulnerability-reporting-and-management/repository-security-advisories) |

### Release documentation

[SECURITY.md](../../SECURITY.md#supported-versions) and [the roadmap](../../ROADMAP.md#L9) still name 1.11.x. [The changelog](../../CHANGELOG.md#L21) groups changes under Unreleased above 1.11.4, while [GitHub releases](https://github.com/jhd3197/ServerKit/releases) list 18 subsequent stable versions through 1.12.0. [The release template](../../.github/workflows/release.yml#L280-L288) suggests fixed credentials, while the [installation guide](../INSTALLATION.md#L271) describes creating an administrator and [the Docker quick start](../../README.md#L114-L130) requires environment setup and explains host limitations.

Choose and publish a supported-version policy. Generate release-specific changes, migration notes, known limits, tested source versions and rollback scope from reviewed release metadata. Link setup instructions by installation mode. Remove the development credential example from the production release template. Verify the support table and actual published instructions as release artifacts.

## Product

### What the issue history suggests

Two panel issues were open in the review snapshot, [freshness](https://github.com/jhd3197/ServerKit/issues/293) and [managed WordPress two-step authentication](https://github.com/jhd3197/ServerKit/issues/272). Seven recently closed December topics cover [Multisite](https://github.com/jhd3197/ServerKit/issues/286), [SOAP support](https://github.com/jhd3197/ServerKit/issues/291), [deployment time zones](https://github.com/jhd3197/ServerKit/issues/301), [incorrect deployment state](https://github.com/jhd3197/ServerKit/issues/300), [database ports](https://github.com/jhd3197/ServerKit/issues/296), [auto-deploy configuration](https://github.com/jhd3197/ServerKit/issues/294) and [template maintenance](https://github.com/jhd3197/ServerKit/issues/285). Use them as regression scenarios. Closed issues are historical signals, not current defects or a representative customer survey.

The [existing-site request](https://github.com/jhd3197/ServerKit/issues/269) is especially useful for positioning. Start with the existing adoption preview, show which files and services will remain untouched, then offer a monitor, verified backup and staged change. This gives a WordPress operator a reason to try ServerKit before committing to a migration.

### Product findings

| Journey | Evidence | Change and acceptance test |
|---|---|---|
| Choose a fleet target | [Server list](../../backend/app/api/servers.py#L385-L428) returns an array with connection state. [Recipes](../../frontend/src/hooks/useRecipeCatalog.js#L26-L40) and [Server Templates](../../frontend/src/pages/ServerTemplates.jsx#L291) expect an object. [Recipes](../../frontend/src/pages/Recipes.jsx#L275-L294) also filters for running while [agents](../../backend/app/services/agent_registry.py#L393) report online. One synthetic connected row became zero choices | Normalize the actual response once, use connection state and required capabilities, and separate offline, loading, empty and failed requests. Exercise both pages with two UUIDs, a workspace change and an unavailable server |
| Connect a server | The [walkthrough](../../frontend/src/data/walkthroughs.js#L300-L354) asks to copy a connection string. The [completion event](../../frontend/src/pages/Servers.jsx#L766-L790) belongs to a different pairing path | Complete on the intended server's connected state. Support both methods. An unrelated connection must not advance the guide |
| Finish setup | [Four intent cards](../../frontend/src/components/setup/SetupStepIntent.jsx#L61-L79) are clickable divs. [Recommendations](../../frontend/src/components/setup/SetupStepSummary.jsx#L51-L119) can fail into an empty list. The [finish path](../../frontend/src/pages/Setup.jsx#L60-L63) returns home | Use native checkboxes or buttons, visible focus and keyboard activation. Distinguish loading, no recommendations and fetch failure. Preserve failed extension names with retry after setup |
| Launch a service | [Service created](../../frontend/src/pages/new-service/useNewServiceForm.js#L510-L523) fires before deploy completion and can fire with automatic deployment disabled | Keep creation status. Add resumable milestones for reachable service, HTTPS where applicable, passing monitor and a proved restore. Failed builds should link back to the relevant console step |
| Deploy Rust | The generated [runtime image](../../backend/app/services/buildpack_service.py#L768-L784) copies release contents into `/app` but defaults to `./target/release/app` there. Confirmed in generated output only | Resolve the chosen binary from the project, ask when ambiguous and copy it to a stable runtime path. Build and serve HTTP from a crate named something other than app. Include a multi-binary project |
| Review a deployment | [Preview settings](../../frontend/src/components/previews/PreviewList.jsx#L153-L164) explain local Dockerfile/buildpack scope. [Rollback](../../frontend/src/components/appdetail/BuildTab.jsx#L157-L169) confirms a version | Show current commit, health, deploy job, cleanup and failure reason together. Before rollback list which image, configuration, files and databases change. Retain unsupported-target explanations |
| Evaluate traffic controls | [The current hour](../TRAFFIC_PROTECTION.md#L7-L12) mixes different policy revisions. Remote sites and direct PHP-FPM are outside this release | Group by activation time and policy revision. Compare served requests, 5xx, p95, exclusions, rejections and coverage on equal windows. Keep fleet changes opt-in until the small-server benchmark passes |

Prioritize existing shared controls, the deploy console, Doctor, the job system and the current design system. The sites above need better connections between existing components. A new dashboard or a framework migration would add work without resolving these failures.

## Competition

Vendor documentation and release notes reviewed on 21 December UTC. These are documented workflows, not a hands-on speed, reliability or security ranking. The January [gap list](FEATURE_GAPS.md) treats Git, marketplace, two-factor authentication and S3 as missing. [Current capabilities](../../README.md#L221-L253) make it a historical checklist. Use outcomes to decide where to invest.

| Competitor | Documented behavior | ServerKit response |
|---|---|---|
| Coolify | [19 December release](https://github.com/coollabsio/coolify/releases/tag/v4.7.13) checks disk capacity before import. [Recovery guidance](https://coolify.io/docs/databases/backups) recommends a separate restore and app read. [PR previews](https://coolify.io/docs/applications/deployments/preview-deployments) update a comment with a URL | Automate the disposable restore and application read. Later, add one opt-in PR status comment linked to the live deploy job |
| Dokploy | [19 December release](https://github.com/Dokploy/dokploy/releases/tag/v0.31.13) surfaces earlier backup pipeline failures and separates preview status from comment delivery | Test failure at each stage. Persist the underlying operation result separately from the notification result |
| CapRover | [3 November release](https://github.com/caprover/caprover/releases/tag/v1.16.0) addressed malformed backup handling and partial one-click resources | Include malformed archives, failed second services, cleanup and safe retry in deploy acceptance tests |
| Ploi | [8 December update](https://ploi.io/news/the-rust-and-go-update) promotes Go and Rust to project types and exposes selected binary, port and runtime output | Make the generated build plan inspectable and boot-test the resulting binary before widening language claims |
| Plesk WP Toolkit | [Smart Updates](https://docs.plesk.com/en/wptoolkit/guide-to-wp-toolkit/smart-updates-for-wordpress/) compares pages before and after updating a clone | Start with checks for homepage, login and a store or form journey on a copy. Add visual comparison only after reliable recovery |
| RunCloud | [WordPress staging](https://runcloud.io/docs/wordpress-staging-environments) shows sync direction and allows selected tables | Preview affected files and tables, preserve newer production orders and test rollback of both halves |
| CloudPanel | [Site wizard](https://www.cloudpanel.io/features/) starts from a familiar site type and keeps daily site controls together | Offer WordPress, existing site, Git service and catalog entry as obvious first actions. Reuse the current wizard |
| Enhance | [Restore choices](https://enhance.com/docs/backup-role/end-user/restore-backup) distinguish full and selected components and explain exclusions | Make the restore review name the affected site, target, timestamp, included data and omitted components |
| 1Panel | [Website backups](https://1panel.pro/docs/v2/user_manual/websites/website_backup/) provide a site-level list, download, import and restore | Provide a portable backup inventory with a tested restore onto a different server |

**Pricing context.** [Coolify](https://coolify.io/pricing) offers free self-hosting and a $5/month cloud base covering two servers. [Dokploy Cloud](https://dokploy.com/pricing) lists $19.99/month for Hobby with compute included. [Ploi](https://ploi.io/pricing) lists a free one-site plan and €8/month Basic for up to five servers. [Enhance](https://enhance.com/pricing) lists $0.15 per site per month in its first tier with a $10 minimum. These buy different things. A comparison should show who pays for the VPS, storage, maintenance and support.

**Positioning experiment.** Lead with “Bring an existing site under management, deploy your next app and prove you can restore both.” Test it with five small agencies and five developers running their own servers. Observe where they hesitate and whether they can recover without assistance. Compare against a feature-led introduction. Treat the sample as qualitative until there is wider evidence. Keep the [MIT core](../../LICENSE) and test interest in optional managed monitoring or scheduled recovery verification only after the local experience is dependable.

## Delivery plan

Suggested order and ownership. These are proposed targets, not current service levels or calendar commitments.

| When | Lead | Deliverable | Exit check |
|---|---|---|---|
| Today | Security maintainer and release owner | Review private reports, assign owners, reconcile affected and fixed releases, clarify the agent build and current support line | Every report has a decision or named next action. No release asset is replaced under an existing version |
| Days 1–7 | Backup and WordPress maintainers | Block unsafe continuation, distinguish offsite failure, fix metadata on reload, mark unsupported drills unavailable | All safety failure cases stop before changes. Every failed remote copy is visible and retryable |
| Days 1–7 | Release engineering | Rehearse a real previous-to-candidate update and publish a unique agent build | No missing acknowledged writes. Same-version, skipped and rollback results reported separately |
| Days 8–30 | Backup and platform teams | Connect authorized drill endpoints, schedules, workers and proof. Test restoration on a second machine | UI → worker → restored contents → status survives reload, including missing ancestors, encrypted archives and offsite-only runs |
| Days 8–30 | Catalog and frontend maintainers | Recheck four failures, publish tested status, repair target selection and walkthrough completion | Each failed check has a passing rerun or a visible limitation. Both server connection methods reach the intended UUID |
| Days 31–60 | WordPress and product teams | Pilot site adoption, staging review, scoped rollback and [managed WordPress 2FA](https://github.com/jhd3197/ServerKit/issues/272) | Preserve a new order through staging. Prove recovery before enforcing any fleet authentication policy. Start with enrollment visibility and administrator opt-in |
| Days 61–90 | Developer experience and performance teams | PR feedback, Rust/Go startup fixtures and a small-VPS performance report | Report preview readiness and cleanup independently, boot real images, publish resource measurements and repeatable test conditions |

### Measures for the next review

1. **Time to first healthy service.** Measure from completing setup to the first successful external health check for the chosen site. Count abandoned and failed attempts separately. Segment host, container-only and remote installations. Baseline first, then aim for a 25% median improvement without a worse 90th percentile.
2. **Recovery coverage.** Of policies requiring a drill, report the fraction with a complete, current, successful restore. Also report the oldest unverified remote copy, age of the newest restorable point, time to recover and skipped or partial proofs. Never remove skipped policies from the denominator.
3. **Catalog reliability.** Show unique eligible templates attempted, passed, failed, stale and excluded per architecture over 30 days. Set a first target of every featured template tested on its current digest within 30 days or visibly marked unverified.
4. **Release confidence.** Track candidate upgrades from the prior stable release, tested rollback, preserved writes, artifact identity and post-upgrade health. Require all applicable checks for a release that changes storage or migrations.
5. **Responsiveness.** [December measurements](../METRICS.md) recorded 44 HTML-linked code files totaling 741,192 gzip bytes, with 3,868,368 gzip bytes across all 167 built code assets. Measure actual dashboard and service-detail load, interaction latency, idle polling, memory and disk on a small VPS. Trial a 20% reduction in linked bytes only if it improves user timing. Measure results separately for cold and warm caches.

Use local counters or consented research. Keep names, hostnames and request contents out of product measurements. For traffic protection, replay the [prior benchmark design](2026-12-16-serverkit-and-templates.md#traffic-and-rust-decision) on a disposable host with a neighboring app. Compare steady traffic and bursts across off, observe and enforce. Require complete accounting and reject a policy that reduces normal successful throughput by more than the proposed 5% budget, even when latency improves.

**Defer** a broad rewrite, more catalog volume as a goal, automatic fleet-wide enforcement and a new design system. Revisit those decisions when performance profiles, user tests or coverage data justify the cost.

## Evidence

- **Snapshot.** Local `dev` [fff5268a](https://github.com/jhd3197/ServerKit/commit/fff5268a8731d449df36e0b1577594822fb39aa4) and [main](https://github.com/jhd3197/ServerKit/commit/9bfe94809dc175bca9c347e7fe18fc94791a6915) matched the remote branch heads and had no file differences. The [v1.12.0 release](https://github.com/jhd3197/ServerKit/releases/tag/v1.12.0) was published 16 December. Only VERSION changed between the source security workflow's commit and the version bump. [WordPress CI](https://github.com/jhd3197/serverkit-wordpress/actions/runs/49697840899) and [extension registry validation](https://github.com/jhd3197/serverkit-extensions/actions/runs/49698273810) passed on 16 December.
- **Local tests.** Windows, Node 22.17.0, Python 3.11.7. Frontend `node --test` passed 290. A focused backend pytest run passed 236, skipped 3 and reported 125 warnings. The checks below used temporary files, in-memory SQLite, synthetic records and test doubles for external effects. They supplement the existing tests and are excluded from those counts.
- **Existing release CI.** The [release run](https://github.com/jhd3197/ServerKit/actions/runs/49744366814) reported 6,313 passes and 208 skips across four main pytest shards. Separate real-binary and Docker jobs passed 16 and 17 cases. Those jobs exercise selected cases, so do not add them to collection counts. The [count job](https://github.com/jhd3197/ServerKit/actions/runs/49744366814/job/153240398560) collected 6,521 against a 6,102 floor. The [Windows snapshot](../measurements/repository.json) collected 6,522. Reconcile platform differences and track skipped critical journeys individually before raising the floor. [Frontend CI](https://github.com/jhd3197/ServerKit/actions/runs/49744366814/job/153240398431) passed the lint, unit and browser steps. These are existing CI results, not a second full local run.
- **Previous reviews.** Local planning notes from July, August, October and November were checked alongside the tracked September and December reports. The July recovery follow-ups anticipated several skipped drill tests. The October top-priority fix series through `4e45ecb5` is in the current ancestry. November's usability work was a scoped pilot. Treat pre-fix findings as history unless current evidence supports them.
- **Limits.** No production hosts, real customer data, destructive restore, live deployment, new vulnerability scan, penetration test, physical-device accessibility session, runtime benchmark or live competitor account was used. CI logs and rolling issues can change. The point-in-time evidence above distinguishes observations, source-only risks and proposals.

### Repeat the focused checks

From the frontend directory run `node --test`. From the backend directory in the test environment, run the following command. The example uses POSIX line continuation.

```sh
python -m pytest -q -p no:cacheprovider --disable-warnings --tb=short \
  tests/test_backup_drill.py tests/test_backup_drill_honesty.py \
  tests/test_backup_drill_integrity.py tests/test_backup_verify_honesty.py \
  tests/test_backup_protection.py tests/test_template_update_recovery.py \
  tests/test_template_catalog_validation.py tests/test_legacy_engine_contracts.py \
  tests/test_traffic_protection.py tests/test_migration_114_server_references.py \
  tests/test_app_attachments.py tests/test_freshness_check.py \
  tests/test_backup_db_port.py tests/test_panel_update.py
```

### Failure cases to convert into permanent tests

| Fixture | Exercise | Required assertion |
|---|---|---|
| Synthetic app, safety option on, snapshot throws | Call the restore job with the write method mocked | Failed safety step, no write and no completion event |
| Two simulated WordPress sites, unsuccessful snapshot result | Call database promotion with the clone replaced by a recorder | No clone, no completed promotion and no advertised rollback without a snapshot |
| One incremental record with a missing parent and a one-file tar in scratch | Compare real chain resolution with the drill handler | Both reject it. No upgrade to drilled |
| One required sample cannot be read | Run the drill with a simulated read failure | Failed proof with the mismatch count |
| Remote copy enabled, simulated provider outage | Run the policy job with a successful local archive | Local preserved, remote failed, retry scheduled, visible notification |
| Temporary SQL gzip file and an encrypted-suffix placeholder | Reload archive inventory, serialize restore selection | Both visible with truthful metadata or an explicit destination prompt. No guessed target |
| Testing app plus standard core job registration | Save weekly, reload, request a drill and consume it | Cadence persists and the right worker runs once. A disabled feature is explicitly unavailable |
