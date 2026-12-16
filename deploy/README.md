# Deployment

The current VPS uses Docker Compose, immutable releases and a separate persistent Checko ledger/cache. Historical direct copies into /var/www are obsolete for this server.

Read [the mandatory production runbook](../docs/deployment.md) before any deployment. All site operations use compose.site.yml + compose.production-site.yml + compose.static-release.yml + compose.checking-budget.yml. Preserve /srv/gro/data/checking across image/release/container updates; do not delete, reset or reinitialize its existing database.

Update only the approved target service. Merge/documentation-only changes do not require redeploy. Keep backend sources, docs, deployment files, Git metadata and secrets outside the public web root. The static Docker build already selects only the intended site/tool assets.
