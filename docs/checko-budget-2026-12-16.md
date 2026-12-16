# Site-wide Checko budget and durable cache

The public site's checking backend enforces **15 outgoing Checko attempts per calendar day**, shared by all visitors and both company/entrepreneur lookups. Days reset at **00:00 Moscow (UTC+03:00)**. This is the site's budget, independent of other applications or the provider's account-wide usage. Checko subscriptions, account balance and API keys are not changed.

The new production entrypoint is `/app/server.py`, built with `tools/counterparty-check/Dockerfile.production`. It includes `checko_limits.py`; it does not depend on the older production adapter or its historical private test gateway. Existing result normalization and public frontend files are retained. The API remains `POST /api/company`.

## Storage and request accounting

SQLite lives in a persistent bind mount `/srv/gro/data/checking` → `/var/lib/gro-checking`, owned by backend UID/GID10002, directory0700/database0600. It is separate from the read-only container filesystem and survives service/container replacement. Never delete this directory or reinitialize its ledger during an ordinary restart/deploy.

Each cache miss obtains one of 64 stable cross-process file locks and rechecks the cache. SQLite `BEGIN IMMEDIATE` serializes global counter reservations; `synchronous=FULL` commits each reservation **before** calling the provider. Different visitors/processes cannot spend the same remaining slot. Same-INN concurrent requests share one upstream result; waiting requests may receive a temporary busy message rather than cause duplicate upstream calls. Fixed lock stripes bound disk usage from arbitrary INNs.

Failed/timeout/HTTP-error attempts still count. A crash between reserving and sending may conservatively consume a slot without a confirmed request; uncertain slots are never refunded. Redirects and automatic retries are disabled, so one reservation cannot become several HTTP calls. Missing, corrupt or read-only ledger blocks outbound calls. Application startup does not create/reset a database automatically.

On the **first** deployment, stop only the old checking container and seed today's usage from its complete retained request-start log. If complete coverage cannot be established, seed15 until the next midnight instead of guessing zero. This migration rule does not recur on subsequent restarts. Initialization refuses an existing DB:

```sh
python /app/checko_limits.py --init /var/lib/gro-checking --day YYYY-MM-DD --used N
```

The operator must determine the correct Moscow day and conservative N; do not run initialization against existing production state.

## Cache and frontend behavior

- Successful matching company/entrepreneur responses: **24 hours from retrieval**, shared across visitors and restarts, including across midnight.
- Successful provider response with no matching entity: one hour; provider error responses/transport failures:60 seconds to suppress repeated charged attempts.
- Cache is checked before the quota. Fresh cached reports remain available when all15 slots have been spent. Expired records require a new counted request; no client refresh/force parameter bypasses the policy.
- Exhaustion returns **HTTP429**, `code=daily_checko_limit`, next reset time and Retry-After. The existing frontend displays the returned friendly error and re-enables its search button. The message explains midnight Moscow reset and continued cache availability; the new message is Chinese for the Chinese-page Referer.
- Health includes budget readiness/counts, without secrets or provider calls. Backend health alone does not establish a provider key's validity.

Provider keys, raw account credentials and client-specific private data are not stored in source. Cache is backend-private, not a static artifact or a public database download. There is no cache export/clear/reset endpoint.

## Verification and release

The [mandatory deployment runbook](deployment.md) defines the four required Compose files, pre/post checks, targeted updates and non-resettable persistent state. Its rules apply to every later site release, including changes unrelated to Checking.

The tests use invented data/mock providers only and run with `--network none`: exact15/16th rejection, simultaneous calls in eight processes, same-INN deduplication, process crash, restart persistence, Moscow midnight, TTL/error/negative caching, invalid input, storage failures, no redirects and actual HTTP429/normalized output. Two distinct test containers additionally retain a used15 counter and cached fake report using a shared QA-only directory. Local Chrome checks the unchanged RU/ZH frontend against a mocked429 API; this is not an actual provider call or production quota reset.

Build using the existing approved Python digest, then operate with base + production-site + static-release + a generated **compose.checking-budget.yml** override. `compose.budget.example.yml` is only a template; image/release must be pinned. Recreate **only checking** with `--no-deps --no-build --pull never --wait`; other services/static image are not deployed. The API key remains in the existing root-only `/srv/gro/secrets/checko.env`.

Retain the old checking image and preflight metadata. If the deployment fails, the automatic rollback restores that service with provider calls **disabled**; it must never silently restore unbounded paid requests. The persistent ledger is retained. Future changes to the site checking image/entrypoint must preserve this budget and mount.

Sources: [SQLite transaction locking](https://www.sqlite.org/lang_transaction.html), [Python urllib redirects](https://docs.python.org/3.12/library/urllib.request.html). Exact release SHA, deployment verification and current seeded count are recorded in the owner's infrastructure checkpoint.
