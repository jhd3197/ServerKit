# Template inventory · 16 December 2026

[Read the audit and action plan](2026-12-16-serverkit-and-templates.md) · [Panel bundle](https://github.com/jhd3197/ServerKit/tree/da4f0a0b18a7ad7d6aec632971655a75d6971ebe/backend/templates) · [Published registry](https://github.com/jhd3197/serverkit-templates/tree/43a5b556a6c3db6a38a930f6310c05d95a9d3114/templates) · [Nightly sweep](https://github.com/jhd3197/serverkit-templates/actions/runs/49718355540)

All 225 distinct app IDs are listed once, in alphabetical order. Panel and registry are **template versions**. A missing version means that source has no such ID. “Same” compares parsed YAML. “Requirements” means the only difference is that the registry lacks the bundled resource requirements. Review the six engine conflicts before syncing.

Checks and image tags describe the registry when present, otherwise the panel. Checks count services with an explicit Compose health check over all services in the stack. Images can also supply checks. The latest column counts default service images tagged exactly :latest after rendering. Git sources use a separate deploy path.

The review column includes overnight errors, work only in the local registry checkout and the combined policy results. Arrows identify candidates for review, never a tested upgrade path. The scope in parentheses identifies a finding that applies to just one source. A blank review means no flag in those checks. Floating, unrecognized or unavailable tags can escape version checks.

| Template ID | Panel | Registry | Difference | Checks | Latest | Review |
|---|---|---|---|---:|---:|---|
| 2fauth | — | 1.0 | Registry only | 0/1 | 1 | — |
| activepieces | — | 1.0 | Registry only | 0/3 | 1 | — |
| actualbudget | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| adguard-home | — | 1.0 | Registry only | 0/1 | 1 | **Startup failed, cause unconfirmed** |
| agentsite | 1.0 | 1.0 | Same | Git | — | — |
| anythingllm | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| apprise-api | — | 1.0 | Registry only | 0/1 | 1 | — |
| appsmith | — | 1.0 | Registry only | 0/1 | 1 | — |
| audiobookshelf | 1.0 | 1.0 | Same | 1/1 | 0 | — |
| authelia | 4.39 | 4.39 | Requirements | 0/1 | 0 | — |
| authentik | 1.0 | 1.0 | Same | 3/4 | 0 | Local draft 2026.11<br>ghcr.io/goauthentik/server:2024.10.5 → 2026.11.0 |
| backrest | — | 1.0 | Registry only | 0/1 | 1 | — |
| baikal | — | 1.0 | Registry only | 0/1 | 0 | — |
| baserow | — | 1.0 | Registry only | 0/1 | 1 | — |
| bazarr | — | 1.0 | Registry only | 0/1 | 1 | — |
| beszel | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| bookstack | 23.12 | 23.12 | Requirements | 0/2 | 0 | Local draft 26.12<br>linuxserver/bookstack:23.12.3 → 26.12.20261215 |
| caddy | 2.7 | 2.7 | Requirements | 0/1 | 0 | — |
| cal-com | — | 1.0 | Registry only | 0/2 | 1 | — |
| calibre-web | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| changedetection | — | 1.0 | Registry only | 0/1 | 1 | — |
| chatwoot | 1.0 | 1.0 | Same | 3/4 | 0 | chatwoot/chatwoot:v4.19.1 → 4.20.3 |
| chroma | 1.0 | 1.0 | Same | 1/1 | 0 | — |
| clickhouse | 26.8 | — | Panel only | 0/1 | 0 | — |
| cockroachdb | 24.1 | — | Panel only | 0/1 | 0 | — |
| code-server | 4.145 | 4.145 | Requirements | 0/1 | 0 | — |
| couchdb | 3.5 | — | Panel only | 0/1 | 0 | — |
| crowdsec | 1.8 | 1.8 | Requirements | 0/1 | 0 | — |
| dashy | — | 1.0 | Registry only | 0/1 | 1 | — |
| directus | 12.6 | 12.6 | Requirements | 0/2 | 0 | directus/directus:12.6 → 12.7 |
| dockge | — | 1.0 | Registry only | 0/1 | 0 | — |
| docmost | — | 1.0 | Registry only | 0/3 | 1 | — |
| documenso | 1.0 | 1.0 | Same | 2/2 | 1 | — |
| docuseal | — | 1.0 | Registry only | 0/1 | 1 | — |
| dokuwiki | — | 1.0 | Registry only | 0/1 | 1 | — |
| dozzle | — | 1.0 | Registry only | 0/1 | 1 | — |
| drawio | — | 1.0 | Registry only | 0/1 | 1 | — |
| drone | 2.28 | 2.28 | Requirements | 0/2 | 0 | — |
| drupal | — | 1.0 | Registry only | 0/2 | 1 | — |
| duplicati | 2.0 | 2.0 | Requirements | 0/1 | 1 | — |
| element | — | 1.0 | Registry only | 0/1 | 1 | — |
| esphome | — | 1.0 | Registry only | 0/1 | 1 | — |
| espocrm | — | 1.0 | Registry only | 0/2 | 1 | — |
| etherpad | — | 1.0 | Registry only | 0/1 | 1 | — |
| excalidraw | 0.17 | 0.17 | Requirements | 0/1 | 1 | — |
| filebrowser | 2.63 | 2.63 | Requirements | 0/1 | 0 | — |
| filestash | — | 1.0 | Registry only | 0/1 | 1 | — |
| firefly-iii | 1.0 | 1.0 | Same | 2/2 | 0 | — |
| flaresolverr | — | 1.0 | Registry only | 0/1 | 1 | — |
| flask-hello-world | 1.0 | 1.0 | Same | 0/1 | 0 | — |
| flowise | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| forgejo | — | 1.0 | Registry only | 0/1 | 0 | — |
| freshrss | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| frigate | — | 1.0 | Registry only | 0/1 | 0 | — |
| garage | 2.5.0 | 2.5.0 | Same | 1/1 | 0 | dxflrs/garage:v2.5.0 → 2.6.0 |
| gatus | — | 1.0 | Registry only | 0/1 | 1 | — |
| ghost | 5.75 | 5.75 | Same | 0/2 | 0 | — |
| ghostfolio | — | 1.0 | Registry only | 0/3 | 1 | — |
| gitea | 1.27 | 1.27 | Same | 0/2 | 0 | — |
| gitlab | — | 1.0 | Registry only | 0/1 | 1 | — |
| gitlab-runner | 16.6 | 16.6 | Requirements | 0/1 | 0 | Local draft 19.6<br>gitlab/gitlab-runner:v16.6.0 → 19.6.2 |
| glances | — | 1.0 | Registry only | 0/1 | 0 | — |
| glitchtip | — | 1.0 | Registry only | 0/5 | 3 | — |
| glpi | — | 1.0 | Registry only | 0/2 | 1 | — |
| gods-eye-view | — | 1.0 | Registry only | Git | — | — |
| gotify | 1.0 | 1.0 | Same | 1/1 | 0 | — |
| grafana | 13.3 | 13.3 | Requirements | 0/1 | 0 | — |
| grav | 1.7 | 1.7 | Requirements | 0/1 | 1 | — |
| grist | — | 1.0 | Registry only | 0/1 | 1 | — |
| grocy | — | 1.0 | Registry only | 0/1 | 1 | — |
| healthchecks | — | 1.0 | Registry only | 0/1 | 1 | — |
| hedgedoc | — | 1.0 | Registry only | 0/2 | 1 | — |
| homarr | — | 1.0 | Registry only | 0/1 | 1 | — |
| homeassistant | 2026.12 | 2026.12 | Requirements | 0/1 | 0 | — |
| homebox | — | 1.0 | Registry only | 0/1 | 1 | — |
| homepage | — | 1.0 | Registry only | 0/1 | 1 | — |
| immich | 3.4 | 3.4 | Requirements | 0/4 | 0 | ghcr.io/immich-app/immich-machine-learning:v3.4.1 • unverified |
| influxdb | 2.7 | 1.0 | Engine conflict | 0/1 | 0 | Keep panel engine metadata<br>influxdb:2.7-alpine → 2.10 (panel) |
| it-tools | — | 1.0 | Registry only | 0/1 | 1 | — |
| jaeger | 2.23 | 2.23 | Same | 0/1 | 0 | — |
| jellyfin | 10.8 | 10.8 | Requirements | 0/1 | 0 | — |
| jellyseerr | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| jenkins | 2.426 | 2.426 | Requirements | 0/1 | 0 | **Missing Jenkins manifest** |
| jitsi | 9111 | 9111 | Requirements | 0/4 | 0 | — |
| joomla | — | 1.0 | Registry only | 0/2 | 1 | mysql:8.0 → 9.7 (LTS) (registry) |
| joplin-server | — | 1.0 | Registry only | 0/2 | 1 | — |
| kanboard | — | 1.0 | Registry only | 0/1 | 1 | — |
| karakeep | 1.0 | 1.0 | Same | 2/3 | 0 | getmeili/meilisearch:v1.56 → 1.60 |
| kavita | — | 1.0 | Registry only | 0/1 | 1 | — |
| kestra | — | 1.0 | Registry only | 0/2 | 1 | — |
| keycloak | 23.0 | 23.0 | Requirements | 0/2 | 0 | — |
| kimai | — | 1.0 | Registry only | 0/2 | 0 | mysql:8.3 → 9.7 (LTS) (registry) |
| komga | — | 1.0 | Registry only | 0/1 | 1 | — |
| kopia | — | 1.0 | Registry only | 0/1 | 1 | — |
| langflow | 1.0 | 1.0 | Same | 2/2 | 0 | — |
| leantime | — | 1.0 | Registry only | 0/2 | 1 | — |
| librechat | 1.0 | 1.0 | Same | 3/3 | 1 | getmeili/meilisearch:v1.35 • held |
| librespeed | — | 1.0 | Registry only | 0/1 | 1 | — |
| lidarr | — | 1.0 | Registry only | 0/1 | 1 | — |
| linkding | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| linkwarden | — | 1.0 | Registry only | 0/2 | 1 | — |
| listmonk | — | 1.0 | Registry only | 0/2 | 1 | — |
| litellm | 1.0 | 1.0 | Same | 1/1 | 0 | — |
| loki | 2.9 | 2.9 | Requirements | 0/1 | 0 | — |
| lychee | — | 1.0 | Registry only | 0/1 | 1 | — |
| mailpit | — | 1.0 | Registry only | 0/1 | 1 | — |
| mariadb | 11.4 | 1.0 | Engine conflict | 0/1 | 0 | Keep panel engine metadata |
| matomo | — | 1.0 | Registry only | 0/2 | 1 | — |
| matrix-synapse | 1.165 | 1.165 | Requirements | 0/3 | 0 | matrixdotorg/synapse:v1.165.0 → 1.167.0 |
| mattermost | 9.2 | 9.2 | Requirements | 0/2 | 0 | Local draft 12.2<br>mattermost/mattermost-team-edition:9.2 → 12.2 |
| mealie | — | 1.0 | Registry only | 0/1 | 1 | — |
| mediawiki | — | 1.0 | Registry only | 0/2 | 1 | — |
| meilisearch | 1.56 | 1.0 | Engine conflict | 1/1 | 0 | Keep panel engine metadata<br>getmeili/meilisearch:v1.56 → 1.60 |
| memos | 1.0 | 1.0 | Same | 1/1 | 0 | — |
| metabase | 1.0 | 1.0 | Same | 2/2 | 0 | metabase/metabase:v0.65.4 → 0.66.1 |
| metube | — | 1.0 | Registry only | 0/1 | 1 | — |
| minecraft-server | — | 1.0 | Registry only | 0/1 | 1 | — |
| miniflux | 1.0 | 1.0 | Same | 2/2 | 0 | miniflux/miniflux:2.3.5 → 2.3.6 |
| minio | 2024-01 | 2024-01 | Requirements | 0/1 | 0 | **Registry authorization failed** |
| mongo-express | 1.0 | 1.0 | Requirements | 0/1 | 0 | — |
| mongodb | 7.0 | 1.0 | Engine conflict | 0/1 | 0 | Keep panel engine metadata |
| monica | — | 1.0 | Registry only | 0/2 | 1 | mysql:8.0 → 9.7 (LTS) (registry) |
| mosquitto | 2.0 | 2.0 | Requirements | 0/1 | 0 | — |
| mysql | 8.4 | 1.0 | Engine conflict | 0/1 | 0 | Keep panel engine metadata |
| n8n | 3.5 | 3.5 | Requirements | 0/2 | 0 | — |
| navidrome | 0.64 | 0.64 | Requirements | 0/1 | 0 | deluan/navidrome:0.64.2 → 0.65.0 |
| neo4j | 5.20 | — | Panel only | 0/1 | 0 | neo4j:5.20 → 2026.11 (panel) |
| netbox | — | 1.0 | Registry only | 0/4 | 2 | — |
| netdata | 2.12 | 2.12 | Requirements | 0/1 | 0 | netdata/netdata:v2.12.3 → 2.13.0 |
| nextcloud | 35.0 | 35.0 | Same | 0/3 | 0 | — |
| nginx-proxy-manager | 2.10 | 2.10 | Same | 0/2 | 2 | — |
| nocodb | — | 1.0 | Registry only | 0/1 | 1 | — |
| node-app | 24 | 24 | Same | 0/1 | 0 | — |
| nodebb | 1.0 | 1.0 | Same | 2/2 | 1 | — |
| nodered | 5.0 | 5.0 | Requirements | 0/1 | 0 | — |
| ntfy | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| odoo | — | 1.0 | Registry only | 0/2 | 0 | odoo:18 → 20 (registry) |
| ollama | — | 1.0 | Registry only | 0/1 | 1 | — |
| ollama-webui | 1.0 | 1.0 | Same | 2/2 | 1 | — |
| onlyoffice | — | 1.0 | Registry only | 0/1 | 1 | — |
| open-webui | — | 1.0 | Registry only | 0/1 | 0 | — |
| otel-collector | 0.120 | 0.120 | Same | 0/1 | 0 | otel/opentelemetry-collector-contrib:0.120.0 → 0.167.0 |
| outline | 0.74 | 0.74 | Requirements | 0/3 | 0 | Local draft 1.13<br>outlinewiki/outline:0.74.0 → 1.13.0 |
| overseerr | — | 1.0 | Registry only | 0/1 | 1 | — |
| pairdrop | — | 1.0 | Registry only | 0/1 | 1 | — |
| paperless-ngx | 1.0 | 1.0 | Same | 3/3 | 0 | — |
| passbolt | — | 1.0 | Registry only | 0/2 | 0 | — |
| payload | 2.5 | 2.5 | Requirements | 0/2 | 0 | — |
| penpot | — | 1.0 | Registry only | 0/5 | 3 | — |
| peppermint | — | 1.0 | Registry only | 0/2 | 1 | — |
| pgadmin | 9.19 | 9.19 | Requirements | 0/1 | 0 | — |
| photoprism | 261029 | 261029 | Requirements | 0/2 | 0 | — |
| php-app | 8.3 | 8.3 | PHP default | 0/1 | 0 | Bundle uses 8.3.36, registry uses 8.3<br>php:8.3.36-apache → 8.3.37 (panel) |
| phpmyadmin | 5.2 | 5.2 | Requirements | 0/1 | 0 | — |
| pigallery2 | — | 1.0 | Registry only | 0/1 | 1 | — |
| pihole | 1.0 | 1.0 | Same | 0/1 | 1 | — |
| pinchflat | — | 1.0 | Registry only | 0/1 | 1 | — |
| pingvin-share | — | 1.0 | Registry only | 0/1 | 1 | — |
| plane | 1.0 | 1.0 | Same | 5/13 | 0 | makeplane/plane-admin:v1.4.3 → 1.5.2<br>makeplane/plane-backend:v1.4.3 → 1.5.2<br>makeplane/plane-frontend:v1.4.3 → 1.5.2<br>makeplane/plane-live:v1.4.3 → 1.5.2<br>makeplane/plane-proxy:v1.4.3 → 1.5.2<br>makeplane/plane-space:v1.4.3 → 1.5.2 |
| planka | — | 1.0 | Registry only | 0/2 | 1 | — |
| plausible | 3.2.1 | 3.2.1 | Requirements | 0/3 | 0 | clickhouse/clickhouse-server:24.12-alpine • held |
| plex | 1.32 | 1.32 | Requirements | 0/1 | 1 | — |
| pocket-id | — | 1.0 | Registry only | 0/1 | 0 | — |
| portainer | 2.19 | 2.19 | Same | 0/1 | 1 | — |
| postgres | — | 1.0 | Registry only | 0/1 | 0 | — |
| postgresql | 16 | — | Panel only | 0/1 | 0 | — |
| postgresql-pgvector | 16 | — | Panel only | 0/1 | 0 | — |
| posthog | 1.0 | 1.0 | Same | 3/9 | 3 | **Registry authorization failed, support hold expired**<br>clickhouse/clickhouse-server:23.11.2.11-alpine → 26.8 (LTS)<br>postgres:12-alpine → 19<br>redis:6.2.7-alpine • support review<br>zookeeper:3.7.0 → 3.10.0 |
| prometheus | 3.13 | 3.13 | Same | 0/1 | 0 | — |
| prompture-hub | 0.0.2 | 0.0.2 | Featured | 1/1 | 0 | — |
| prowlarr | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| python-app | 3.12 | 3.12 | Same | 0/1 | 0 | — |
| qbittorrent | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| qdrant | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| rabbitmq | 4.4 | 4.4 | Same | 1/1 | 0 | — |
| radarr | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| rallly | — | 1.0 | Registry only | 0/2 | 1 | postgres:14-alpine → 19 (registry) |
| redis | 7.2 | 1.0 | Engine conflict | 0/1 | 0 | Keep panel engine metadata |
| redis-commander | 0.8 | 0.8 | Requirements | 0/1 | 1 | — |
| registry | 3.1 | 3.1 | Requirements | 0/1 | 0 | — |
| rocketchat | 8.9 | 8.9 | Requirements | 0/3 | 0 | — |
| roundcube | — | 1.0 | Registry only | 0/1 | 1 | — |
| rustdesk-server | — | 1.0 | Registry only | 0/2 | 2 | — |
| sabnzbd | — | 1.0 | Registry only | 0/1 | 1 | — |
| seafile | 14.0 | 14.0 | Requirements | 2/3 | 0 | — |
| searxng | 1.0 | 1.0 | Same | 2/2 | 1 | — |
| securo | — | 1.0 | Registry only | 0/6 | 4 | — |
| sftpgo | — | 1.0 | Registry only | 0/1 | 1 | — |
| shlink | — | 1.0 | Registry only | 0/1 | 1 | — |
| signoz | 1.0 | 1.0 | Same | 4/7 | 0 | clickhouse/clickhouse-server:25.12.5-alpine • held<br>signoz/signoz-otel-collector:v0.144.15 → 0.166.0<br>signoz/signoz:v0.150.0 → 0.154.1 |
| smokeping | — | 1.0 | Registry only | 0/1 | 1 | — |
| snipe-it | — | 1.0 | Registry only | 0/2 | 1 | **Missing Snipe-IT manifest** |
| solidping | — | 0.41.0 | Registry only | 0/3 | 0 | nginx:1.28.0-alpine → 1.31 (registry)<br>python:3.12.12-alpine3.22 → 3.12.16 (registry) |
| sonarqube | 10.3 | 10.3 | Requirements | 0/2 | 0 | — |
| sonarr | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| stirling-pdf | 1.0 | 1.0 | Same | 1/1 | 1 | — |
| strapi | 5.62 | 5.62 | Requirements | 1/2 | 0 | — |
| syncthing | 2.1 | 2.1 | Requirements | 0/1 | 0 | — |
| tandoor | — | 1.0 | Registry only | 0/1 | 1 | — |
| tautulli | — | 1.0 | Registry only | 0/1 | 1 | — |
| technitium | — | 1.0 | Registry only | 0/1 | 1 | — |
| thelounge | — | 1.0 | Registry only | 0/1 | 1 | — |
| torre | — | 0.3.4 | Registry only | 0/1 | 0 | — |
| traefik | 3.7 | 3.7 | Requirements | 0/1 | 0 | — |
| transmission | — | 1.0 | Registry only | 0/1 | 1 | — |
| trilium | — | 1.0 | Registry only | 0/1 | 1 | — |
| twenty | — | 1.0 | Registry only | 0/4 | 2 | — |
| typesense | 1.0 | 1.0 | Same | 1/1 | 0 | — |
| umami | 2.9 | 2.9 | Requirements | 0/2 | 0 | — |
| uptime-kuma | 1.23 | 1.23 | Same | 0/1 | 0 | — |
| valkey | 8 | — | Panel only | 0/1 | 0 | — |
| vault | 2.2 | 2.2 | Requirements | 0/1 | 0 | — |
| vaultwarden | 1.37 | 1.37 | Requirements | 0/1 | 0 | — |
| verdaccio | — | 1.0 | Registry only | 0/1 | 0 | — |
| victoriametrics | — | 1.0 | Registry only | 0/1 | 1 | — |
| vikunja | 1.0 | 1.0 | Same | 1/1 | 0 | — |
| wallabag | — | 1.0 | Registry only | 0/1 | 1 | — |
| wallos | — | 1.0 | Registry only | 0/1 | 1 | — |
| watchtower | — | 1.0 | Registry only | 0/1 | 1 | — |
| wg-easy | 1.0 | 1.0 | Same | 0/1 | 0 | Local draft 15<br>ghcr.io/wg-easy/wg-easy:13 → 15 |
| wikijs | 2.5 | 2.5 | Requirements | 0/2 | 0 | — |
| windmill | — | 1.0 | Registry only | 0/3 | 0 | — |
| wordpress | 7.1.4 | 7.1.4 | Same | 0/3 | 0 | wordpress:7.1.4-php8.3-apache → 7.1.5 |
| wordpress-external-db | 7.1.4 | 7.1.4 | Same | 0/1 | 0 | wordpress:7.1.4-php8.3-apache → 7.1.5 |
| zigbee2mqtt | 2.14 | 2.14 | Requirements | 0/1 | 0 | koenkk/zigbee2mqtt:2.14.3 → 2.14.4 |
