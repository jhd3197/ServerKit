# Traffic protection for a managed site

Open **Services → your service → Settings → Traffic protection**. The policy is off by default. It applies to a local Docker, WordPress or Python service with a published HTTP upstream and a panel-managed, enabled nginx site. Custom or modified nginx files need a drift review first. Remote targets, direct PHP-FPM and static sites are outside this release.

## Try it on a single site

1. Choose **Observe** and a narrow public path such as `/catalog`. That matches `/catalog` and `/catalog/books`. It leaves `/catalogue` alone. The default `/` covers every eligible path. Use a safe verification path such as `/health` that answers a local HEAD request with a 2xx or 3xx. For HTTPS the certificate must verify on the server.
2. Start with limits appropriate to the service. The suggested values are 10 requests per second per client IP, an extra burst of 20, and 50 concurrent eligible requests across the site. These are editable examples. Confirm that nginx sees the real client addresses before enforcing behind a CDN, NAT or another proxy. The policy does not trust forwarded headers on its own.
3. Select **Preview changes** and inspect the generated nginx diff. **Apply policy** installs both limits in dry-run mode. Compare a normal interval and a representative burst. Check both customer journeys and your service's upstream latency. A dry-run count is an estimate of policy decisions under the traffic observed.
4. After applying a change, wait for a complete minute. **Current** shows the latest verified policy. When a previous activation is also available within the last hour, **Previous** shows the same number of complete minutes immediately before the change. Compare the displayed times and revision identifiers. Check 2xx and 5xx responses, eligible requests, exclusions, rejections and upstream p95 together. A lower latency after dropping requests alone does not establish an improvement.
5. To enforce, select **Enforce** with exactly the observed settings, preview again, apply and confirm. Change the settings in **Observe** first to try another limit. To detach, select **Off**, preview and **Remove protection**. The previous normal vhost is regenerated using the current domain, TLS, cache and WordPress settings.

## Reading a comparison

**All policies** keeps the original last-hour totals, including the current open minute. It is the only view available for policies saved before activation history was introduced. New changes retain the last two verified activations. Each comparison omits minutes that contain a reload and the open minute. Once the previous period falls outside the last hour, **Current** expands to the available closed minutes. Counters follow nginx log completion times. A long request can finish after a policy change. Avoid drawing conclusions from partial coverage or different workloads.

The one-hour request metrics response includes `policy_windows` when activation history is available. The current interval comes first. An empty list means there is no closed minute yet. Each interval includes UTC bounds, the mode, a settings revision, coverage, response totals and percentiles calculated from the combined histograms. Other periods keep their existing totals.

## Reuse a tested set of limits

Select **Export active limits** on a service in Observe or Enforce mode. The version 1 JSON file contains the per-IP rate, burst and site concurrency. The site's identity, paths, mode, preview token and traffic data stay on the server.

On another service, choose **Import limits**. The editor retains the destination's public path and verification path, switches the draft to Observe and clears any earlier preview. Review both paths, especially a default of `/`. Importing a file makes no server changes. Preview and apply on that site, then check its own traffic before enforcing. Files with additional fields, unknown versions or invalid limits are rejected.

## What nginx limits

Only GET and HEAD requests in the selected path qualify. Requests carrying cookies, authorization, an X-API-Key, query arguments, upgrades, a Range header, content length or transfer encoding bypass both limits. Event streams advertising `text/event-stream`, common asset extensions and common sensitive path segments such as checkout, cart, admin, API, auth, payments, uploads, webhooks and WordPress sign-in are excluded. The exact list is in [traffic.py](../backend/app/services/nginx/traffic.py). Custom authentication, streaming and checkout routes cannot all be inferred. Select only paths you know are public.

nginx uses its [request limiter](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html) with `nodelay`. A client exceeding its rate and burst gets HTTP 429. The [connection limiter](https://nginx.org/en/docs/http/ngx_http_limit_conn_module.html) returns 503 when too many eligible requests are in progress. This measures work at the proxy, including cache hits and slow clients. It does not reserve database capacity. Existing exact WordPress limits remain separate. No new requests are retried by this policy.

Each enabled service declares one 1 MiB rate zone and one 128 KiB concurrency zone across its certificate groups. The policy, maps and named log format live in its existing site file. Disabling removes those declarations. No extra proxy process is needed. nginx continues serving the approved file if the panel stops.

## Apply and recovery

The preview digest covers the application, previous policy, current file, new limits and candidate file. Edits invalidate it. Application changes share the deploy lock. A site with unmanaged changes is left untouched.

The panel checks the verification path on the first domain over loopback, validates the nginx configuration and reloads it. An exact, site-specific location under `/.well-known/serverkit-traffic-…` confirms which policy is running. Only a loopback request can receive its signature. The panel checks the verification path again and then saves the policy. Failure after reload triggers restoration and verification of the previous generation. An explicit rollback failure requires immediate operator inspection. A HEAD response only verifies this path, so still test sign-in, checkout and writes with real application workflows before wider use.

## API and repeatable tests

All paths are under `/api/v1/apps/<app_id>/traffic-protection`. GET returns availability, the current policy and input bounds. POST to `/preview` accepts a `policy` object. PUT the normalized `policy` and `digest` returned by preview to the base path. Changes require the developer gate and write access to the app. GET requires read access. Metrics are available under `/api/v1/bandwidth/apps/<app_id>/requests?period=1h`.

The browser test uses synthetic API responses. The Docker test uses only the local image `nginx:1.28.0-alpine`, loopback inside the container, no host mounts and no published ports.

```sh
cd backend
python -m pytest tests/test_traffic_protection.py tests/test_request_metrics.py
SERVERKIT_TRAFFIC_DOCKER=1 python -m pytest tests/test_traffic_nginx_docker.py
cd ../frontend
node scripts/traffic-browser.mjs
```

Use `PLAYWRIGHT_CHANNEL=chrome` for the browser test when a local Chrome installation is available. A production traffic benchmark and automated fleet rollout are separate work. See the [original audit](audits/2026-12-16-serverkit-and-templates.md#traffic-and-rust-decision) for the proposed workload and stopping conditions.
