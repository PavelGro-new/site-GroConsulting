# Counterparty Check

Frontend and backend source for `https://checking.gro-consult.ru/`.

Production uses a server-side `.env` with `CHECKO_API_KEY`. Do not commit real keys.

The current Docker backend includes `checko_limits.py`: global15 attempts per Moscow day and a durable24h response cache. State lives outside releases at `/srv/gro/data/checking` and must survive updates. Every site Compose command includes `compose.checking-budget.yml`; never initialize/reset the existing DB. See the [mandatory deployment runbook](../../docs/deployment.md) and [budget details](../../docs/checko-budget-2026-12-16.md).

Tracked:

- `public/` - static frontend.
- `server.py` - Python backend used by the production service.
- `server.js` - historical development variant; not approved as the protected production backend.
- `.env.example` - safe configuration template.

Not tracked from the old local folder:

- real `.env`;
- temporary relay files;
- old Checko diagnostics captures and packet dumps.
