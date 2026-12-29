# Current State

**Updated:** 2026-12-29

## Repository reality

A Python service with its own website. The deleted `/landing-page` or `/landing` frontend is not present, and the old `.agents` reports claiming a 91-test React application cannot be independently verified. Those reports are preserved as historical product input in the PRD appendix, not as implementation evidence.

## Implemented

- Merchant configuration and integer-paise economics: `precourier/config.py`, `precourier/ledger.py`.
- Domain vocabulary and legal order transition graph: `precourier/domain.py`.
- API-key authentication and tenant-scoped access: `precourier/tenancy.py`, `precourier/api/deps.py`.
- SQLite schema, repositories, idempotency, order lifecycle, outcomes, ledger persistence: `precourier/store/`.
- Holds, bounded release, adoption modes, and fail-open service path: `precourier/states.py`.
- Consent, quiet-hours, channel, budget, and cancellation guards: `precourier/guards.py`.
- Hash-chained audit events: `precourier/audit.py`.
- Indian phone and PIN/geography helpers: `precourier/pii.py`, `precourier/geo.py`.
- Isolated synthetic world and truth database: `precourier/worldgen/`.
- Learning: trained and calibrated risk models with a registry, promotion gate, rollback, daily drift check and automatic retraining (`ml.py`, `jobs.py`).
- Accounts: sign-up, email confirmation, password reset, Google sign-in, two-step login, teams with owner/ops/viewer roles, several stores per person (`accounts.py`).
- Connections per merchant, encrypted: WhatsApp, MSG91 SMS, Razorpay, Shopify (sign-in or token), WooCommerce, courier tracking (`connections.py`, `vault.py`).
- Store write-back: hold, release, corrected address, mark paid, cancel (`storesync.py`).
- The buyer's page at `/b/...` in English, Hindi, Bengali, Marathi, Telugu, Tamil and Kannada.
- Razorpay payment links and full refunds. WhatsApp replies typed by a person, within 24 hours.
- Privacy: export, erasure, retention, Shopify's privacy webhooks.
- Billing through Razorpay subscriptions, off unless configured. An unpaid store falls back to shadow mode.
- Operations: encrypted daily backups with rotation and restore, integrity checks, alerts, `/metrics`, a pause for failing providers, one lock per merchant.
- Website: landing, account, legal (draft) and console pages in `precourier/web/`.
- Current test suite: 301 passing tests. Local load check: about 118 orders a second, 95% under 100 ms.

## Not built, or not proven

- **No provider has been run against its real service.** They are tested with stand-ins.
- No model has been trained on real orders.
- PostgreSQL and more than one server. SAML single sign-on. Part payment.
- Booking couriers and live serviceability checks; only tracking updates come in.
- Uplift models, which need outcomes from a control group first.
- Regional-language text has not been checked by native speakers, and the legal pages have not been checked by a lawyer.

## Current API

- `GET /health`
- `POST /v1/orders`
- `GET /v1/orders`
- `GET /v1/orders/{order_id}`
- `POST /v1/orders/{order_id}/resolve`
- `POST /v1/orders/{order_id}/release`
- `POST /v1/orders/{order_id}/cancel`
- `POST /v1/outcomes`
- `POST /v1/holds/sweep`
- `POST /v1/orders/{order_id}/messages/inbound`
- `GET /v1/orders/{order_id}/messages`
- `POST /v1/backtest`
- `GET /v1/reports/roi`
- `GET /v1/audit`
- `GET /v1/health` (plus `/health`)
- Accounts, team, connections, privacy, billing and store webhooks: see `/docs`.
