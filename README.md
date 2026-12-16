# GRO Consulting site

Production site and MVP tools for GRO Consulting.

## Structure

- `/index.html` - Russian landing page.
- `/zh/index.html` - Chinese landing page.
- `/tax/` and `/zh/tax/` - tax regime calculator on the main domain.
- `/assets/` - site assets, partner logos and EDO logos.
- `/tools/currency-calculator/` - standalone currency calculator for `currency.gro-consult.ru`.
- `/tools/counterparty-check/` - counterparty check frontend and backend sources for `checking.gro-consult.ru`.
- `/tools/tax-calculator/` - standalone development copy of the tax calculator.
- `/services/site-leads-api/` - Telegram lead relay API for site forms.
- `/docs/project-structure.md` - deployment and ownership notes.

## Secrets

Real `.env` files are not tracked. Use `.env.example` files as templates and keep production secrets only on the server.


## Deployment rule

Current VPS operations follow [the mandatory Docker deployment runbook](docs/deployment.md). Every site operation includes `compose.checking-budget.yml` together with the other three site files. Retain the persistent Checko ledger/cache at `/srv/gro/data/checking`; never reset/reinitialize it on an update. Merge alone does not require a production redeploy.

Do not copy the whole repository to the main web root. The repository contains backend and tool sources under `/tools/` and `/services/`.

The static image for `https://gro-consult.ru/` contains only:

- `index.html`
- `zh/`
- `tax/`
- `assets/`
- favicon and app icon files

Standalone tools are routed to their own domains from the corresponding images. Historical direct-copy `/var/www` instructions are obsolete for the current VPS.
