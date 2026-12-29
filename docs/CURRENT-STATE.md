# Current State

**Inspection date:** 2026-09-02

## Repository reality

The repository is an uncommitted Python backend foundation. The deleted `/landing-page` or `/landing` frontend is not present, and the old `.agents` reports claiming a 91-test React application cannot be independently verified. Those reports are preserved as historical product input in the PRD appendix, not as implementation evidence.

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
- Current test suite: 271 passing tests.
- Added December 2026: trained and calibrated risk models (logistic and boosted trees) with a registry, promotion gate and rollback; effectiveness learning from outcomes; signed webhooks with retry and replay; LLM or rule address extraction; buyer consent and opt-out API; demo shop, simulated carrier and Telegram demo channel.
- Also added: console pages for money, costliest returns, policy, CSV projection and model health; English plus Hindi demo messages and Hindi yes/cancel replies.
- Deployment: Docker image, startup safety checks, rate and size limits, admin CLI, online backup, owner/ops/viewer key roles. Channels: WhatsApp Cloud API templates and replies; Shopify and WooCommerce order webhooks. Never run against the real services.
- Ported from pull request 2: Razorpay payment links (off without keys, never run against real Razorpay) and a control group with an incrementality report (off by default, no significance test).
- Not built: SMS, part payment, store write-back, live carriers, buyer-data deletion and retention, SSO, alerting, drift monitoring, per-buyer language preference or regional languages beyond Hindi. Hindi text has not been reviewed by a native speaker. No model has been trained on real orders.

## Partial or absent

The default decision path now uses the deterministic `RuleDecider`; it persists first-pass feature/risk/diagnosis artifacts, applies the integer economic gate, and has no outbound provider by default. The simulated address-repair channel is explicit test/verification infrastructure only. A durable `action_outbox` records provider intent, attempts, retries, and provider references before any adapter call. Provider contracts and HMAC webhook primitives are defined, but no vendor is enabled. A read-only operator console at `/console` visualizes authenticated recent orders in every state plus reasoning, gate, message, outcome, and audit data. Merchant configuration and API-key lifecycle are available through tenant-scoped control-plane endpoints. `tools/provision_local.py` is developer setup only and does not enable the simulator. A zero-dependency synthetic backtest, sensitivity grid, ten-seed aggregation, live ROI/audit reports, historical CSV projection, and deterministic address verification are present. Carrier/store/payment adapters, production messaging, storefront checkout, webhook delivery, bandit learning, model registry, LLM composition, and payment conversion remain absent or partial.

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

The report endpoints now use synthetic provenance for backtests and persisted merchant provenance for live ROI. Historical CSV onboarding, a real carrier/channel, and a full merchant UI are still implementation targets.

## Known foundation risks

- External actor calls are coupled to the transaction boundary.
- Incentive and discount accounting are incomplete.
- Terminal/negative hold validation needs hardening.
- Some order commercial fields are omitted from immutability checks.
- Audit export does not yet provide a complete PII policy.
- Outcome retries, correction identity, and cross-tenant foreign-key ownership need explicit enforcement.

These are tracked in `docs/ROADMAP.md` and must not be hidden by new feature work.
