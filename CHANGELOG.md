# Changelog

Notable changes to the ServerKit control panel (Flask backend and React frontend),
organized by published release using [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

This history was backfilled on 2026-09-07 from the
[published GitHub releases](https://github.com/jhd3197/ServerKit/releases) and the
commits between their tags. Dates are GitHub publication dates in UTC. Each
version heading links to its release; each comparison links to the source changes.
Summaries describe changes introduced in that release, not a guarantee that later
versions retain the same interface or architecture.

Coverage starts at **1.6.25**, the earliest published panel release available for
this backfill. It is a baseline, not the project's first commit. Version bumps
without a published release are included in the next published release's range.
Earlier development history remains in
[Git history](https://github.com/jhd3197/ServerKit/commits/v1.6.25/).
The [agent](https://github.com/jhd3197/serverkit-agent/releases) has its own
release history; historical `agent-v*` tags are not panel releases.

## [Unreleased]

### Upgrade notes

These changes take something away that worked before. Check them if other people use your panel.

- A Compose service that people who are not admins can change needs an admin's approval before it can use the server itself: host folders, the Docker socket, privileged mode, host networking. Services that already run keep the access they have. The service page shows what was asked for and an **Allow this access** button.
- The File Manager shows accounts that are not admins the folders of their own services only.
- The switches under Settings > Users now apply to every area. If you turned something off for a person, they lose it now. Services you shared with them stay shared.
- These are for admins only: the reverse proxy settings of a server, restore points of cron, firewall, DNS and Nginx, copying a host folder into a volume, DNS zones and certificates, workspace limits.
- Pages behind a private link (`/p/<name>`) are kept apart from the panel's address. A service that needs its own cookies or sign-in there should use a domain.
- Agents behind the bundled Nginx now report their real address. If a server's allowed addresses list only `127.0.0.1`, add the agent's address before you update.
- Self-registration creates accounts with the `viewer` role. Sign-in through an outside provider creates an account only if the provider confirms the email address.
- Adding an API key, an email address or two-factor to an account asks for the password again if you signed in more than five minutes ago. Scripts that create API keys must send `current_password`.
- Database dumps of the panel itself move to `/var/backups/serverkit/panel-db`.
- `fromSecret` and `fromService` in a `serverkit.yaml` find only what belongs to the service's own workspace. Anything without a workspace counts as Default. If a service in another workspace uses a vault, database or service that is not in that workspace, its variable is empty at the next deploy, and the log says `Env reference ... unresolved`. Before you update, move the service it uses on the workspace's page or attach it, add the secret to a vault in that workspace, and have an admin assign the database with `POST /api/v1/databases/managed/adopt` and the workspace's id in `X-Workspace-Id`. Secrets from `generate: true` and databases the panel installed for a manifest or framework are carried over.
- The log shows an error at each start while `SECRET_KEY` or `JWT_SECRET_KEY` is a published default or too short.

### Added

- Import one site from a Plesk Linux subscription backup. Choose a document root and MySQL databases, review exclusions, and open the service's domain settings to verify the copy before switching traffic.

### Fixed

- A managed database that runs in a Docker container (`host_kind` `docker`) is now backed up and restored inside its container with `docker exec`. It no longer needs a published port or a `pg_dump` / `mysqldump` on the host that matches the server version. Scheduled backups, pre-deploy snapshots and their restores all use it.
- Local Docker Compose deployments and bootstrap commands now use app-wide panel variables for `${VAR}` and build secrets. Panel values take precedence over `.env`. Variables targeted at one service stay in that service's container.
- Multi-site imports now require an explicit site and database selection. Same-folder aliases stay together. Separate nested sites, unrelated database users and account-wide scheduled jobs stay out of the copy.
- The wizard shows staged files, checks restored tables and preserves the selected resources on retry. A completed import no longer promises a running service for every domain.
- The database explorer now lists tables and runs queries in PostgreSQL containers. It reads credentials from both Compose environment formats and the panel. Only admins receive database passwords.
- A staging, development or multidev copy of a WordPress site gets the site's files. For a site in containers the compose folder was copied instead, over a folder the new container already used, so WordPress and WP-CLI failed after a restart. If the files cannot be copied, no environment is created. The copy gets its own `wp-config.php`; constants added to production's file are not carried over.
- Such a copy also gets the content of a site in containers. Its database was looked for on the host, and the copy was reported as created without it. A small container can need more than a minute for its first database start, so the panel now waits up to five. If the content still cannot be copied, no environment is created, because an empty WordPress lets anyone who opens it finish the installation.
- Creating a copy of a WordPress site with a domain no longer fails with an error 500. The copy's address is based on the primary domain, and its links are changed to that address once.
- Turning on the firewall for an app finds its nginx site file by the app's domains, not only by the file name.

### Security

- The panel checks the memory and CPU limits of a new WordPress environment itself. Before, a site's owner could add settings of their own to its containers through a limit, unless the WordPress extension was 1.2.0 or newer.
- Lists now show only the workspaces an account belongs to, with or without an active workspace. This covers vaults, webhook endpoints, managed databases, container registries, system events and search. Resource tags, domain checks and server template assignments follow the resource they describe.
- System events no longer include the audit trail for anyone but admins. Other accounts see their workspaces' events and the ones they caused.
- Reading container details, logs, service logs and files on a paired server now needs write access in its workspace. The `viewer` role, globally or in that workspace, still sees the server. Command history shows parameters and results to admins only.
- References in a `serverkit.yaml` stay inside the service's workspace, for databases, vault secrets, generated secrets, services and backup policies. A manifest cannot take over a database record of another workspace.
- Host logs under `/var/log`, nginx site configuration and nginx logs are for admins only, in the file manager too. The nginx log type accepts only `access` or `error`.
- File downloads send the session in a header instead of the address, so it no longer reaches access logs. If other people can read this server's nginx logs, end the sessions that were open before you upgraded.
- Agent plugin settings, background job payloads and the recycle bin list are for admins only.
- Creating a vault or webhook endpoint outside a workspace is for admins only. Other accounts could create one but never open it.
- Lists of services, containers, ports, DNS records and monitors show accounts that are not admins only what they own or were given. Read-only access to a service hides the values of its variables and deploy settings.
- Repositories are handled without running their hooks or following links that leave the checkout. Commits with such links are refused for services that people who are not admins can change.
- Passwords, tokens and variables stay off command lines, out of logs and the audit trail, and in files that only the panel can read.
- Offboarding is complete: deactivating or demoting an account ends its API keys, invitations and subscriptions.
- Names, ports and hostnames that belong to another service are refused before Nginx or Docker sees them.
- Webhooks check who sent a request before doing any work. Public addresses limit request size, rate and open connections.
- The installer and updater no longer use predictable names in `/tmp`, and the panel sends its security headers over plain HTTP too.
- Extensions installed from an address are repaired only from the same archive.

## [1.12.2] - 2026-12-21

### Fixed

- The updater now reads the full Docker container list. A match at the start of a long list could previously send an all-Docker installation down the host update path.
- The image freshness check can read the complete Immich machine-learning tag history. Where the tag list is the only source, the check requires a complete list and a matching pin before reporting it as current.

## [1.12.1] - 2026-12-21

### Upgrade notes

- Panel links require an administrator and HTTPS. Configure [private peers](SECURITY.md#before-upgrading-linked-panels) before updating.
- Host updates now stop the panel writer before taking the final database snapshot and running migrations. Allow time for the snapshot and migration during the panel maintenance window. Host nginx keeps serving managed sites.
- If you run Authelia 4.39, keep the existing installation in place and back up the configuration and data. Moving to the new volume layout requires a manual migration.

### Fixed

- Restores and promotions stop if the requested safety copy is incomplete or unreadable. Host database promotions keep excluded tables.
- Database backup listings retain the engine and destination through a refresh. Confirm the target before restoring older archives.
- Backup policies show remote copy failures, offer a retry and report restore proof separately. See [recovery limits](docs/BACKUP_PROTECTION.md).
- Fleet selectors agree on online server identities. Setup can resume on the dashboard and tracks health, HTTPS and recovery. Preview rows show errors, runtime details and expiry.

## [1.12.0] - 2026-12-16

This section summarizes the [changes since 1.11.4](https://github.com/jhd3197/ServerKit/compare/v1.11.4...v1.12.0),
including the intervening 1.11 maintenance releases. See the [release history](https://github.com/jhd3197/ServerKit/releases)
for individual builds. The 1.12.0 release includes traffic protection and
[reproducible measurements](docs/METRICS.md).

### Added

- WordPress multisite networks on subdomains: the site's nginx config also
  answers `*.<network domain>`, so every `<slug>.<host>` reaches the network,
  and the host's certificate is expanded to cover it. The network type and
  domain are kept on the site, so redeploys and restores keep the wildcard.
- New WordPress sites build the PHP SOAP extension, so WooCommerce no longer
  warns that `SoapClient` is missing and SOAP payment gateways work.
- Agent permission levels (Monitor / Protect / Full), enforced by the agent and
  reported to the panel. Adds a signed `POST /api/v1/agent/report` endpoint for
  report-only Monitor agents, per-server level and service-check state (server
  list badge and health, server detail panel), offline / service-down alerts
  through the existing fleet alerts and notification channels, audited level
  changes, and a panel-side command gate. The panel cannot set the level; it is
  changed on the server with `serverkit-agent permissions set`. See
  [docs/AGENT_PERMISSION_LEVELS.md](docs/AGENT_PERMISSION_LEVELS.md). Migration
  112. The Add Server commands now pass `--level` / `-Level`.
- `GET /api/v1/servers` now accepts an API key (`X-API-Key`) carrying the
  `servers:read` scope, in addition to the usual JWT, so external tools can
  poll the server list read-only without a short-lived token. JWT callers are
  unaffected; keys without the scope are refused. The Agent GUI extension's
  read routes (`capabilities`, `frame`, `surface`) take the same scope in
  its next release; the copy bundled here is still JWT-only.

### Security

- Require a one-time setup code to create the first administrator, so reaching
  a freshly installed panel first is no longer enough to claim it. The
  installer prints the code, the panel logs it at startup, and
  `serverkit setup-code` shows it again; it stops working once the admin exists.
  Unattended installs can set `SERVERKIT_ADMIN_EMAIL`/`SERVERKIT_ADMIN_PASSWORD`
  to create the admin directly, and automation can pin `SERVERKIT_SETUP_CODE`.

### Fixed

- Wildcard certificates renew. Certbot's timer never had the DNS provider's
  credentials, so every wildcard certificate (base domains and subdomain
  multisite networks) would have expired after 90 days. The panel now renews
  them twice a day with the connected Cloudflare or Route 53 account, including
  certificates issued before this release, and notifies admins when one is
  within 21 days of expiry and can't be renewed.
- "Renew now" and "Renew all" work for wildcard certificates, and no longer
  time out on certbot's random delay of up to 8 minutes.
- The wildcard form on the SSL page sends the credentials under the names the
  API reads; certbot always received empty ones.
- Auto deploy can be turned on or off on a connected service (Settings → Git
  and deploy) without disconnecting the repository. Saving a connected
  service's Git settings also keeps its webhook token and deploy history; it
  used to issue a new token, which silently broke every webhook URL already
  registered with the Git provider.
- Database backups and restores use the database's port. A managed database
  on a non-default port (for example a second PostgreSQL on 5433) was always
  dumped and restored on 5432/3306: the wrong server, or none at all. The
  port now reaches `pg_dump`, `psql`, `mysqldump` and `mysql` for scheduled
  backups, pre-release snapshots, their restores and the backup API.
- The Docker tab on a server's detail page lists that server's images by
  name and tag again, with readable sizes and dates. The agent reports
  images as `repo_tags`, byte counts and epoch seconds, but the tab read
  the CLI fields, so every row showed `<none>` and raw numbers. It now
  uses the Docker page's image accessors, moved to `dockerHelpers.js`.
- A service's Recent deployments card and Events tab show the running release
  as "Live" and count it as successful; it read "Pending" with "0 successful".
  Builds in progress show "Building" or "Deploying", a release the next deploy
  replaced reads "Replaced" instead of "Rolled back", and each deploy shows its
  commit and real trigger.

- Importing a Git repository that has a `docker-compose.yml` now deploys the
  compose project — every service it declares — instead of building only its
  Dockerfile, which started the web container without its database.
- "Deploy latest" on a Docker app from Git now builds the configured branch's
  latest commit; it rebuilt the checkout already on disk.
- A push webhook for a Docker app now rebuilds and restarts it; it only pulled
  the code, so the old containers kept serving.
- Switching a Git app to another branch works on imported apps (they are
  cloned single-branch, so the new branch was never fetched).
- Redeploying a compose app on a host with the legacy `docker-compose` v1 no
  longer fails the preflight by mistaking the app's own ports for a conflict.
- An uploaded archive holding a single file (such as a lone
  `docker-compose.yml`) extracted to an empty directory.
- `serverkit create-admin`, `reset-password`, `unlock-user`, `make-admin`,
  `activate-user` and `deactivate-user` ignored their flags and always prompted.
- The panel's database no longer grows without bound on a busy box: old job
  log lines, successful background checks (now kept a day) and a dozen history
  tables (audit and error logs, notifications, deployment jobs, cron runs,
  webhook and event deliveries, sandbox runs) are pruned on a schedule.
- Updates no longer leave the downloaded release behind in `/tmp`, and no longer
  keep a second full copy of the previous version as a tree backup.
- Deployment times are correct outside UTC. The API sent them without a
  timezone, so the browser read UTC as local time: in Nepal (UTC+5:45) a deploy
  from minutes ago showed as "6 hours ago".
- Git deploys of non-Docker services show when they ran in Recent deployments and
  Deployment history; their entries had no date.

### Changed

- Complete and improve Traditional Chinese translations.
- New Settings → Storage page: where the disk goes, the previous version kept
  for rollback, a Free up space action and the retention settings.
- Admins are notified when the panel host's disk reaches 85% and again at 95%,
  and a deploy is refused before anything stops when under 512 MB is free.
- The previous version's install is removed 24 hours after a healthy update.
- On disks under 50 GB, ServerKit keeps shorter history by default and one
  upgrade snapshot instead of three; panel logs are rotated and new app
  containers get a log size cap.
- Let the template catalog certification test point at an external registry
  tree (`SERVERKIT_TEMPLATES_DIR`, `SERVERKIT_TEMPLATES_INDEX`), so the
  official template registry's CI holds every template to the installer's
  rules before a merge publishes it.

### Fixed

- Hold the log viewer to its allowed directories. A folder whose name only
  begins with an allowed root, such as `/opt-private` next to `/opt`, was
  treated as though it sat inside that root and could be read, searched and
  cleared through the Log Files tab.
- Keep panel-internal files out of the log viewer entirely. On the standard
  install layout the panel's own directory sits under the allowed root
  `/opt`, so the Log Files tab could read — or clear — the backend `.env`
  and database. The log viewer now shares the file manager's protected-roots
  exclusion.
- Make extension hot-load work on a live panel. Flask refuses to register a
  blueprint once the app has served its first request, so an extension
  installed on a running panel had no API routes until a restart — its pages
  loaded, but every call failed, with POSTs surfacing as a 405 (the Malware
  Scanner custom-path scan, #144). Blueprint registration now waives Flask's
  setup guard for the duration of the call, which is safe in the panel's
  single-worker threaded deployment.
- Count only the requested window in the failed-login check. The Security →
  Events card "Failed login attempts (24h)" and its alert counted every
  failure still in the auth log, which under the usual weekly log rotation is
  up to a week of SSH attempts, so the number was inflated and the alert kept
  firing on old attempts.

## [1.11.4] - 2026-09-12

Covers the 1.11.1 through 1.11.3 version bumps, which shipped only as dev
prerelease builds.

### Added

- Publish active applications, domains, deployments, and managed databases to
  ServerKit Cloud, with optional process diagnostics and selected log sources.
- Publish dev prerelease builds for the Cloud release lab from a separate,
  push-only release job.

### Fixed

- Stop the Connect client when ServerKit Cloud revokes its access: honor the
  relay's close-reason frame, which production edges deliver where a custom
  close code is stripped, and treat a revoked long-poll the same way instead
  of reconnecting forever.
- Refetch the signing keys once when a Cloud command arrives signed with a key
  the cached JWKS predates, and only then refuse an unknown key.
- Warn on the first failure of a metrics build streak and after five empty
  collections, instead of logging silently at debug level.
- Fix first-run sidebar preferences and extension loading.
- Require explicit consent before sending diagnostics or collecting logs, and
  redact structured secrets and short authorization credentials locally.
- Recover unacknowledged log batches within their byte and expiry limits;
  continue past oversized lines and drain deployment logs across batches.
- Exclude recycled resources, strip credentials from repository metadata,
  reject symlinked log files, and use the primary domain for WordPress admin links.
- Preserve repeated application log occurrences and read the production panel
  error log.
- Fix backend test-factory compliance and the settings browser-test timing race.
- Update the demo link in all four README translations.

[Source changes since 1.11.0](https://github.com/jhd3197/ServerKit/compare/v1.11.0...v1.11.4).

## [1.11.0] - 2026-09-08

### Added

- Configure connection-bound AI task models, routing strategies and guarded
  fallbacks through the AI Assistant settings.
- Set spending and generation limits, and inspect AI usage with user and
  workspace accounting.
- Add browser coverage for AI management and shared settings interfaces.

### Fixed

- Refresh the bundled extension registry and generated API inventories.
- Normalize usage-report user and workspace filters before quota calculations.
- Raise the clean-checkout backend test floor from 5,110 to 5,205 tests.

[Source changes since 1.10.0](https://github.com/jhd3197/ServerKit/compare/v1.10.0...v1.11.0).

## [1.10.0] - 2026-09-08

### Added

- Save named AI provider connections with encrypted credentials, a default
  connection, and a connection/model selector for new chats. Existing chats
  retain their original connection and model.
- Discover Prompture providers and gateway models, including OmniRoute,
  Prompture Hub and LM Studio, and test connections with a real chat request.
- Use Prompture 1.11 native gateway streaming and tool calls while preserving
  exact model IDs and routing aliases.

### Fixed

- Serve the runtime-extension vendor shims (`/serverkit-vendor/*.mjs`) as
  `text/javascript` from the shipped nginx vhosts. Stock nginx has no `.mjs`
  MIME entry and returned `application/octet-stream`, so every runtime-loaded
  extension (WordPress, Git, Mail, Fail2ban, ...) failed with "Failed to fetch
  dynamically imported module: blob:..." on fresh installs.
- Exclude SQLite database files from the updater's install-tree snapshot so
  the dedicated database backup does not duplicate them.

[Source changes since 1.9.29](https://github.com/jhd3197/ServerKit/compare/v1.9.29...v1.10.0).

## [1.9.29] - 2026-09-08

### Fixed

- Evaluate fleet alert thresholds every minute and send opened/resolved alerts
  to administrators through the notification bus.
- Preserve memory, disk and network measurements from agent heartbeats through
  the shared metrics writer.
- Report actual metrics-history retention and coverage instead of silently
  returning partial results for longer requested windows.
- Use database-specific time buckets so aggregated metrics work on SQLite as
  well as PostgreSQL.
- Send the caller's redirect URI on the Bitbucket OAuth authorize hop so the
  flow returns to the panel origin it started from, matching the token
  exchange (PR #139).
- Resolve application logs and metrics from the recorded runtime container
  before falling back to Compose files and name matching, and render JSON log
  lines as readable structured entries (PR #136).
- Keep remote application log requests on their assigned server instead of
  looking up the recorded container on the panel host.
- Avoid restarting service metrics requests when unrelated application metadata
  refreshes.
- Close the container inspector when opening Logs or Exec so it can no longer
  cover those surfaces (PR #137).

[Source changes since 1.9.28](https://github.com/jhd3197/ServerKit/compare/v1.9.28...v1.9.29).

## [1.9.28] - 2026-09-05

### Fixed

- Backfilled users.auth_version during upgrades so existing users can still log in.
- Cleared stale service metrics when runtimes change, kept the Docker inspector clear of action buttons, and restored Settings table surfaces.

### Security

- Enforced MFA, scoped API keys and revocable sessions; tightened authorization for Socket.IO subscriptions, event delivery and AI resource access.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.25...v1.9.28).

## [1.9.25] - 2026-09-05

### Added

- Reported agent identifiers to ServerKit Cloud and added repository parameters to development-only simulated deployments.

### Fixed

- Repaired GitHub App manifest setup, responsive navigation and the database toolbar.
- Replaced corrupted IBM Plex Sans assets and changed metrics-history requests to avoid content blockers.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.24...v1.9.25).

## [1.9.24] - 2026-09-03

### Added

- Added CLI pairing with ServerKit Cloud, an outbound relay connection, periodic metrics summaries, backup-destination configuration and signed client updates.
- Added commands encrypted to the server's own key and reporting of server policy capabilities.

### Fixed

- Dispatched the connect CLI command correctly; made doctor and lifecycle commands read the frontend layout from nginx.
- Preserved frontend image assets in release tarballs.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.22...v1.9.24).

## [1.9.22] - 2026-09-01

### Fixed

- Prevented bundled but uninstalled extensions from rendering through the legacy plugin loader.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.21...v1.9.22).

## [1.9.21] - 2026-09-01

### Added

- Added optional walkthrough guides, extension-contributed walkthroughs and the Walkthrough Studio extension, with translations across 16 locales.

### Fixed

- Restored start, stop and restart for Docker apps without a Compose project while retaining Compose as the default deployment path.
- Prevented browser-driver postinstall downloads from filling the build disk.
- Made application purge reclaim all ServerKit-managed app directories and corrected walkthrough step completion and selection.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.18...v1.9.21).

## [1.9.18] - 2026-09-01

### Changed

- Indexed foreign-key columns to improve related-record lookups.

### Fixed

- Fixed application purge failures caused by dependent database rows; repaired deletion cascades and added an orphan-cleanup migration.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.17...v1.9.18).

## [1.9.17] - 2026-08-31

### Added

- Added one-click panel updates from Settings → About, with translations.

### Fixed

- Served Vite build output with a static server that accepts the deployed hostname.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.15...v1.9.17).

## [1.9.15] - 2026-08-31

### Fixed

- Kept Node development dependencies when a build-pack application has a build step, so build tools remain available.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.14...v1.9.15).

## [1.9.14] - 2026-08-31

### Changed

- Moved Git, Email Server, Cloudflare Zone Ops and LocalKit extension sources into standalone repositories.

### Fixed

- Passed declared build inputs when deploying repository templates.
- Handled null status-page request bodies, escaped values in Telegram alerts and made overlapping security-posture installs safe.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.11...v1.9.14).

## [1.9.11] - 2026-08-31

**Upgrade note:** The extracted security tools and self-hosted Git interface now
require their matching extensions. Review the installed extensions after updating.

### Changed

- Moved ClamAV/YARA, Fail2ban, Lynis, automatic security updates and container-image scanning into installable extensions; added minimal, recommended and hardened setup choices.
- Moved self-hosted Gitea management into the Git extension and relocated Email Server and Cloudflare Zone Ops frontends into their extensions.

### Fixed

- Showed template validation errors in the deploy drawer and directed app-name conflicts with deleted apps to the Recycle Bin.
- Refreshed the bundled extension catalog.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.10...v1.9.11).

## [1.9.10] - 2026-08-29

### Added

- Added policy-driven replica scaling for local Compose apps, a WordPress shared-state contract and edge login rate limiting.
- Added an extension connection-provider contract and optional Redis-backed rate-limit storage.

### Fixed

- Applied the domain selected in the template deploy drawer, included attached volumes in capacity checks, and corrected scaling-policy rollback and null handling.
- Fixed distro compatibility probes and raised modals above the shell status bar.

### Security

- Hardened nginx configuration writes and certificate issuance; enabled trust for the signed first-party extension catalog.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.9...v1.9.10).

## [1.9.9] - 2026-08-28

### Fixed

- Made environment-variable export/import lossless and resistant to injected content.
- Corrected cron line matching, SSH-key deletion IDs, restricted authorized-key parsing, firewall parsing and Postfix address matching.
- Placed WAF includes in the serving nginx block and preserved them during drift repair.
- Guarded PHP pool paths and restored the Observed server-mode interface.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.7...v1.9.9).

## [1.9.7] - 2026-08-26

### Added

- Added server restore points, checkpoint lifecycle APIs and a combined restore timeline.

### Fixed

- Preserved frontend assets in release builds and allowed clearing an environment variable's description.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.9.5...v1.9.7).

## [1.9.5] - 2026-08-22

### Added

- Added guided operator walkthroughs, resumable recipes and recipe catalog installation.
- Added disk-space reclamation in the panel and a creation palette with recipe shortcuts.

### Changed

- Redesigned the application shell and File Manager; combined operational tools and the AI assistant in a tabbed shell console.

### Fixed

- Made smooth scrolling respect reduced-motion preferences and protected recipe handoff secrets through encrypted storage.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.130...v1.9.5).

## [1.7.130] - 2026-08-22

### Added

- Added authorized resource attachments to AI chat, capability-aware resource pickers and editable dashboards with undo history.
- Added a shared operations dock for run progress and service logs, plus the serverkit disk command.

### Fixed

- Bounded updater disk use and added retention for job telemetry.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.125...v1.7.130).

## [1.7.125] - 2026-08-21

### Fixed

- Prevented tab-overflow navigation from crashing routes and consolidated error-state rendering.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.124...v1.7.125).

## [1.7.124] - 2026-08-21

### Added

- Added further language bundles for the localized panel.

### Changed

- Made releases immutable and required passing checks for main-branch promotions.

### Fixed

- Restored Appearance settings rendering and corrected backend locale ordering.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.121...v1.7.124).

## [1.7.121] - 2026-08-21

### Added

- Completed Spanish translations and converted remaining user-visible panel text to translation keys.

### Fixed

- Corrected translated labels and sentence composition, and updated Settings links in the AI drawer and Docker gate.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.119...v1.7.121).

## [1.7.119] - 2026-08-20

### Added

- Added per-user language preferences, a language selector, locale-aware formatting and translated authentication, onboarding and shell text.
- Shared localization support with extensions and checked extension SDK compatibility at installation.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.116...v1.7.119).

## [1.7.116] - 2026-08-20

### Security

- Required an explicit authorization decision for every mutating route and restricted workspace creation to administrators.
- Rejected unsigned webhooks as unauthenticated.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.113...v1.7.116).

## [1.7.113] - 2026-08-19

### Added

- Added managed databases to the Recycle Bin and reported host specification changes and filesystem inventory.
- Added firewall safeguards against enabling rules that cut off SSH or deleting the last SSH-access rule.

### Fixed

- Distinguished unavailable measurements and failed health probes from zero usage, healthy status or successful backup verification.
- Recorded caught API, webhook and queue failures in monitoring; fixed error-page request races.
- Reconciled agent tunnels on both transports and made server selection workspace-aware.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.105...v1.7.113).

## [1.7.105] - 2026-08-18

### Added

- Added Monitoring → Errors with filters, a detail drawer, deduplicated backend exceptions and frontend error reporting.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.104...v1.7.105).

## [1.7.104] - 2026-08-16

### Changed

- Added consistent JSON API error handlers and application logging.

### Fixed

- Shipped agent installers in the Docker image, downloaded agents from the separate serverkit-agent repository and corrected release lookup.
- Made enrollment commands fail visibly on download errors; returned server errors when installer assets are missing.
- Restored the offline extension catalog and corrected its checksums.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.99...v1.7.104).

## [1.7.99] - 2026-08-14

### Added

- Added SERVERKIT_EXTERNAL_PROXY and SERVERKIT_CONFIG installer configuration.

### Fixed

- Restored panel Docker startup and nginx startup when PANEL_DOMAIN is configured.
- Fixed Debian 13 installation with Python 3.13, upgraded SQLAlchemy for compatibility and prevented unattended apt prompts.
- Corrected trusted client-IP handling for host installs.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.95...v1.7.99).

## [1.7.95] - 2026-08-14

### Added

- Added deployment preflight checks before stopping the live application, fleet doctor integration and extension permission/dependency visibility.
- Added default-deny firewall and Fail2ban setup, plus a reusable Let's Encrypt contact.

### Fixed

- Made backup repair actions functional and distinguished queued repairs from completed ones.
- Detected conflicting AAAA records before certificate issuance, improved certbot discovery and corrected nginx health reporting.
- Fixed the File Manager Web config shortcut and surfaced email installation errors.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.94...v1.7.95).

## [1.7.94] - 2026-08-13

### Added

- Added chat-notification connection editing, testing and default selection.

### Fixed

- Redacted notification transport errors, rejected null updates and limited credential re-encryption to changed fields.
- Wrote extension manifests with consistent LF newlines.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.91...v1.7.94).

## [1.7.91] - 2026-08-13

### Added

- Added saved table views, shareable view links, multi-column sorting, column visibility, grouping, keyboard navigation and bulk selection.
- Added the Recycle Bin with application and domain restore/purge, favorites, recent visits and quick-create actions.

### Fixed

- Preserved HTTPS when domains change and restored domain nginx configuration from the Recycle Bin.
- Reduced SQLite locking with WAL and busy timeouts; stopped overlapping pollers and coalesced duplicate API requests.

### Security

- Closed Git argument injection in repository URLs, application paths and branches (GHSA-8vx6-432p-h62q).

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.83...v1.7.91).

## [1.7.83] - 2026-08-06

### Added

- Added extension-install deep links.

### Fixed

- Returned users to their intended page after login and tightened redirect validation.
- Corrected the default template repository and verified downloaded template content.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.82...v1.7.83).

## [1.7.82] - 2026-08-06

### Added

- Added extension signature verification, publisher keys, signature badges and installation consent.
- Expanded the extension SDK with UI primitives and providers for backups, templates and event types.

### Fixed

- Restored curl-pipe installation under strict shell variable checking.

### Security

- Hardened extension downloads, update consent and hook registration.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.81...v1.7.82).

## [1.7.81] - 2026-08-04

### Security

- Closed resource-access and authorization gaps in deployment jobs, vaults, queues, Docker and databases; enforced app access on deployment reads.
- Updated the cryptography dependency.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.79...v1.7.81).

## [1.7.79] - 2026-08-03

### Changed

- Updated README variants with a demo-video badge. This release contains documentation changes only.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.78...v1.7.79).

## [1.7.78] - 2026-08-03

### Added

- Added daily GitHub security-advisory checks with admin notifications and capacity-aware setup profiles.

### Security

- Blocked File Manager access to panel-internal paths and corrected protected-root matching (GHSA-rm3m-9mvw-68fh).

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.76...v1.7.78).

## [1.7.76] - 2026-07-29

### Changed

- Rebuilt cron creation as a drawer with the shared schedule picker and added a consistent standalone-page layout.

### Fixed

- Resolved a page-shell CSS name collision and corrected schedule-picker styling and drawer padding.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.75...v1.7.76).

## [1.7.75] - 2026-07-28

### Added

- Added Monitors and Incidents pages and promoted status checks to first-class monitors.

### Changed

- Rebuilt the cron list using the shared list-page layout.

### Fixed

- Separated TLS certificate checks from the monitor polling clock and corrected monitoring layout defects.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.74...v1.7.75).

## [1.7.74] - 2026-07-27

### Fixed

- Used SQLite's online backup API for consistent pre-upgrade snapshots and pg_dump for PostgreSQL installations.
- Selected the backup engine from DATABASE_URL, verified backups, added automatic restoration on failure and capped retention.
- Recognized prebuilt virtual environments with unquoted VIRTUAL_ENV assignments.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.68...v1.7.74).

## [1.7.68] - 2026-07-26

### Fixed

- Hardened updater migrations against startup side effects and virtual-environment mismatches; distinguished database corruption from probe failure.

### Security

- Enforced files.read and files.write permissions in the File Manager (GHSA-4wqh-7f4f-5qmx).
- Prevented hostname command injection in Postfix installation and removed shell interpolation from the syslog unit filter (GHSA-mc93-rc3x-fpgq).

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.65...v1.7.68).

## [1.7.65] - 2026-07-26

### Added

- Added persistent, rearrangeable dashboard boards and widget editing.
- Expanded database tools with engine installation, table creation, dump import and engine-extension management.
- Added template capacity checks, deployment retry, console focus mode and a severity map; refreshed Services, Templates, Backups and Monitoring interfaces.
- Expanded extension support for fleet commands, backups, doctor checks, search, storage and deployment jobs.

### Fixed

- Restored MariaDB inspection, service logs and usage metrics; corrected Compose v1 flag handling.
- Made privileged commands non-interactive with timeouts and reduced panel image size and AI startup overhead.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.59...v1.7.65).

## [1.7.59] - 2026-07-23

### Added

- Added the theme gallery, live preview, theme import, registry browsing, a panel default and Theme Studio.
- Bundled 11 Venezuelan-inspired themes.

### Fixed

- Validated theme previews and improved theme token wiring and registry caching.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.56...v1.7.59).

## [1.7.56] - 2026-07-23

### Fixed

- Made serverkit update recognize an updater script even when it is not executable.

### Security

- Bound extension review stamps to package hashes, exposed trust levels and hid unreviewed entries outside development mode.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.53...v1.7.56).

## [1.7.53] - 2026-07-23

### Added

- Added the full-page Deploy Console with live logs, asynchronous deployment jobs, retry and links from deployment activity.
- Delivered runtime ESM extension frontends to production panels and added a Minecraft extension foundation.

### Security

- Added a guard against unsafe HTML rendering sinks.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.51...v1.7.53).

## [1.7.51] - 2026-07-22

### Changed

- Moved linked-panel setup into a third tab in the Add Server drawer.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.49...v1.7.51).

## [1.7.49] - 2026-07-22

### Fixed

- Accepted Compose file paths returned by linked panels when resolving project locations.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.48...v1.7.49).

## [1.7.48] - 2026-07-22

### Added

- Added ServerKit-to-ServerKit peering through embedded agent mode.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.47...v1.7.48).

## [1.7.47] - 2026-07-22

### Added

- Exposed LocalKit site and sync capabilities during pairing.

### Fixed

- Fixed template installs stuck at zero progress and deployed repository apps when created.
- Kept relative template files in the build context instead of treating them as host bind mounts, and pinned Prompture Hub to a published version.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.45...v1.7.47).

## [1.7.45] - 2026-07-21

### Added

- Added resumable LocalKit transfers, chunked pushes and code pulls.
- Added an installation test sandbox.

### Changed

- Used the serverkit.ai extension index by default and included catalog logos.

### Fixed

- Included target-server names in deployment jobs and hardened installation scripts.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.43...v1.7.45).

## [1.7.43] - 2026-07-20

### Added

- Added the LocalKit bridge and an analytics extension with collection, reporting, tracking snippets and WordPress/nginx integration.

### Changed

- Moved seven builtin extensions into standalone repositories, unified loading skeletons and made newly created environment variables secret by default.

### Security

- Added per-IP login throttling and explicit trusted-proxy handling for client addresses.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.40...v1.7.43).

## [1.7.40] - 2026-07-16

### Changed

- Refreshed the ServerKit logo.

### Fixed

- Placed page-title updates inside the authentication provider.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.39...v1.7.40).

## [1.7.39] - 2026-07-16

### Changed

- Made prebuilt release updates the default so servers do not need Node to rebuild the panel.
- Moved status pages, remote access, cloud provisioning and FTP backends into extensions; added recommended extension installation during setup.

### Fixed

- Corrected installer Node requirements, updater bind-host substitution and a removed Slack icon import.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.37...v1.7.39).

## [1.7.37] - 2026-07-15

### Added

- Added configurable panel titles, selectable login layouts and persistent per-install favicon colors.

### Fixed

- Started local-image apps without a source directory and corrected login-layout and favicon application.

### Security

- Strengthened insecure-secret checks, bound the API to loopback by default and added search-engine noindex handling.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.35...v1.7.37).

## [1.7.35] - 2026-07-13

### Added

- Added Kubernetes management and Tramo automation extensions with starter templates and template browsing.

### Changed

- Replaced the Workflow Builder with Tramo Automations and renamed Marketplace navigation to Extensions.
- Built the frontend stage natively for multi-architecture Docker releases.

### Fixed

- Displayed a Not Found page for unknown or uninstalled extension routes; removed retired extension leftovers and quarantined extensions that break builds.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.29...v1.7.35).

## [1.7.29] - 2026-07-11

### Added

- Added unified entity and Settings search, a three-step New Service wizard and GitHub App manifest setup.
- Supported repository templates and a custom Dockerfile path in serverkit.yaml.
- Added JSON output and shell completion for operator CLI commands.

### Fixed

- Forwarded CLI flags unchanged through the command wrapper.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.25...v1.7.29).

## [1.7.25] - 2026-07-10

### Added

- Expanded serverkit.yaml with multi-container units, ports, volumes, bootstrap commands, image-based services and network references.
- Added setup-health checks, fleet survey/doctor actions, backup restore drills, DNS cutover tools and SSH site import.
- Added cron run history, notification digests and preferences, GitHub-based extension installation with consent, and GPU monitoring.

### Fixed

- Restored missing authorization checks, migrations, fleet services and UI components after repository recovery.
- Preserved image assets in release tarballs and corrected bundled extension manifests.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.16...v1.7.25).

## [1.7.16] - 2026-07-04

### Added

- Added serverkit.yaml planning and application, secret/service references, health checks, drift detection and fleet targeting.
- Added migration importers for cPanel, DirectAdmin and Hestia, plus WordPress import over SSH.
- Added database-user management, Adminer SSO, query process controls, engine tuning, application resource limits and server speed tests.
- Added Stalwart mail, authoritative DNS and CrowdSec extensions, nginx micro-cache controls, bandwidth accounting and .htaccess conversion.

### Security

- Added container cloud-metadata egress protection, scoped file-integrity monitoring and job-backed malware scans.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.11...v1.7.16).

## [1.7.11] - 2026-07-03

### Fixed

- Restored WebSocket connections by using a plain threaded Gunicorn worker compatible with the panel's Socket.IO mode.
- Stopped extension pages from rendering on unrelated routes.
- Prevented caching of the SPA entrypoint and warned about stale panel nginx ports.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.10...v1.7.11).

## [1.7.10] - 2026-07-03

### Added

- Added remote-agent-specific File Manager shortcuts and stored agent-reported installation directories.

### Fixed

- Preserved .env secrets and the database when rerunning installation; fixed no-domain installs and updater rollback/re-entry failures.
- Hardened installation, removal and CLI commands for minimal systems and distro differences.
- Verified agent download checksums and paged release discovery.
- Reported the real version and install directory on Docker and custom-directory installs.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.7...v1.7.10).

## [1.7.7] - 2026-07-02

### Added

- Added remote extension catalogs, checksum-verified installation, configuration forms, update checks and admin notifications.
- Added extension-owned models, jobs, permissions, settings sections and tab contributions.

### Changed

- Moved WordPress, Email, Cloudflare Zone Ops, FTP, cloud provisioning, remote access and status-page functionality into builtin extensions.
- Preserved installed extensions across panel updates.

### Fixed

- Kept Marketplace visible across onboarding presets and guarded invalid chart timezones.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.5...v1.7.7).

## [1.7.5] - 2026-07-01

### Added

- Added managed databases and volumes, private container-registry credentials and a global WordPress plugin library.
- Added multiple publishing base domains, wildcard HTTPS and domain selection during site creation.

### Changed

- Served the panel frontend from host nginx and reloaded nginx during panel updates to keep hosted apps reachable.

### Fixed

- Attached subdomains for all managed app types and surfaced incomplete publishing configuration.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.3...v1.7.5).

## [1.7.3] - 2026-06-26

### Fixed

- Aligned docker-compose.yml with the then-current frontend-container and host-backend deployment layout.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.2...v1.7.3).

## [1.7.2] - 2026-06-25

### Added

- Added multi-distro and init-system detection, firewall setup, Python bootstrap support and a unified uninstall flow.
- Added version-aware updates, dry-run handling, self-updating bootstrap and a concurrent-update lock.

### Fixed

- Improved rollback behavior and tolerated a missing serverkit.conf during updates.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.1...v1.7.2).

## [1.7.1] - 2026-06-25

### Changed

- Unified Services detail pages, deployment activity, observability, SSL management and backup policies.
- Standardized the frontend on shared SCSS components and added consistent loading, confirmation and empty states.

### Fixed

- Protected ServerKit's own containers from lifecycle actions and detected all-Docker deployments during updates.

### Security

- Sanitized sidebar SVG icons and hardened rendered Markdown links.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.7.0...v1.7.1).

## [1.7.0] - 2026-06-24

### Added

- Added projects and environments, shared resources and variables, pull-request previews and proxy stacks.
- Added build packs, configuration snapshots, API scopes, onboarding and an expanded application template catalog.
- Added per-site WordPress Fail2ban jails and shared-variable injection for Compose deployments.

### Changed

- Added preflight checks, offline support and atomic blue/green installation/update infrastructure.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.6.33...v1.7.0).

## [1.6.33] - 2026-06-23

### Added

- Added application and WordPress detail loading skeletons.

### Changed

- Combined domains, DNS zones and Dynamic DNS into one interface and restricted Connections administration.

### Fixed

- Improved install/update/uninstall handling and restored the SSL status-bar layout.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.6.32...v1.6.33).

## [1.6.32] - 2026-06-23

### Added

- Added Cloudflare zone settings, cache purge, WAF rules, Workers, Tunnels and R2/KV/D1 tools.
- Added backup-protection policies, scheduling and a global storage-cost view.

### Fixed

- Used the WordPress database URL for canonical site links and corrected Python compatibility, migration logging and frontend health checks.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.6.30...v1.6.32).

## [1.6.30] - 2026-06-22

### Added

- Added a DNS ownership ledger, zone mirror, change activity and failure notices.
- Added wildcard/per-site subdomain modes and a managed-records view.

### Changed

- Unified Cloudflare credentials through a shared connection and added domain-aware panel URLs.

### Fixed

- Made the release builder work on Windows/Git Bash.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.6.29...v1.6.30).

## [1.6.29] - 2026-06-22

### Added

- Added unified background jobs for deployments, workflows and scheduled backups, with an admin Jobs page.
- Added a correlated telemetry stream, notification center and queue-backed email notifications.

### Fixed

- Activated the backup scheduler, enforced workspace server quotas and improved workspace switching.
- Bounded large telemetry payloads and refined release packaging with a smoke test.

[Full comparison](https://github.com/jhd3197/ServerKit/compare/v1.6.25...v1.6.29).

## [1.6.25] - 2026-06-21

### Changed

- Established the earliest published panel release covered by this backfill, with the Flask/React control panel, application and database management, Docker operations, backups and server monitoring.
- Moved the agent into the separate serverkit-agent repository and introduced a dedicated panel release workflow.

[Unreleased]: https://github.com/jhd3197/ServerKit/compare/v1.12.2...dev
[1.12.2]: https://github.com/jhd3197/ServerKit/releases/tag/v1.12.2
[1.12.1]: https://github.com/jhd3197/ServerKit/releases/tag/v1.12.1
[1.12.0]: https://github.com/jhd3197/ServerKit/releases/tag/v1.12.0
[1.11.4]: https://github.com/jhd3197/ServerKit/releases/tag/v1.11.4
[1.11.0]: https://github.com/jhd3197/ServerKit/releases/tag/v1.11.0
[1.10.0]: https://github.com/jhd3197/ServerKit/releases/tag/v1.10.0
[1.9.29]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.29
[1.9.28]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.28
[1.9.25]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.25
[1.9.24]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.24
[1.9.22]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.22
[1.9.21]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.21
[1.9.18]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.18
[1.9.17]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.17
[1.9.15]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.15
[1.9.14]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.14
[1.9.11]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.11
[1.9.10]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.10
[1.9.9]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.9
[1.9.7]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.7
[1.9.5]: https://github.com/jhd3197/ServerKit/releases/tag/v1.9.5
[1.7.130]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.130
[1.7.125]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.125
[1.7.124]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.124
[1.7.121]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.121
[1.7.119]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.119
[1.7.116]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.116
[1.7.113]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.113
[1.7.105]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.105
[1.7.104]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.104
[1.7.99]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.99
[1.7.95]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.95
[1.7.94]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.94
[1.7.91]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.91
[1.7.83]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.83
[1.7.82]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.82
[1.7.81]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.81
[1.7.79]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.79
[1.7.78]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.78
[1.7.76]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.76
[1.7.75]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.75
[1.7.74]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.74
[1.7.68]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.68
[1.7.65]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.65
[1.7.59]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.59
[1.7.56]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.56
[1.7.53]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.53
[1.7.51]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.51
[1.7.49]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.49
[1.7.48]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.48
[1.7.47]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.47
[1.7.45]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.45
[1.7.43]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.43
[1.7.40]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.40
[1.7.39]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.39
[1.7.37]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.37
[1.7.35]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.35
[1.7.29]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.29
[1.7.25]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.25
[1.7.16]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.16
[1.7.11]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.11
[1.7.10]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.10
[1.7.7]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.7
[1.7.5]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.5
[1.7.3]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.3
[1.7.2]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.2
[1.7.1]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.1
[1.7.0]: https://github.com/jhd3197/ServerKit/releases/tag/v1.7.0
[1.6.33]: https://github.com/jhd3197/ServerKit/releases/tag/v1.6.33
[1.6.32]: https://github.com/jhd3197/ServerKit/releases/tag/v1.6.32
[1.6.30]: https://github.com/jhd3197/ServerKit/releases/tag/v1.6.30
[1.6.29]: https://github.com/jhd3197/ServerKit/releases/tag/v1.6.29
[1.6.25]: https://github.com/jhd3197/ServerKit/releases/tag/v1.6.25
