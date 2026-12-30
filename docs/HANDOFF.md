# Current Handoff

**Date:** 2026-12-29
**Status:** product built end to end; no provider has been run against its real service

## Read first

`PRD.md`, `docs/CURRENT-STATE.md`, `docs/MVP.md`, `docs/ARCHITECTURE.md`, `docs/API-CONTRACTS.md`, `docs/INDIA-READINESS.md`, and `docs/ROADMAP.md`.

## Evidence

301 tests pass; see `docs/CURRENT-STATE.md` for what they cover and what is not proven.

## Safe next task

Connect one real store in shadow mode, one provider at a time, and fix what the real services do differently from the stand-ins in `tests/test_platform.py`.

## Never assume

- `NullDecider` is not a production risk model.
- `NoChannelActor` is not a messaging integration.
- A schema table is not an implemented feature.
- Static PIN data is not carrier serviceability.
- A payment enum is not verified payment.
- `release=true` on an error means every unidentified parcel may ship.
- Synthetic or landing-page metrics are merchant results.

## Required handoff updates

Record changed files, tests, exact command output, PRD sections affected, unresolved contracts, security/PII impact, India readiness, and the next phase. Keep `PRD.md` additive-only. This task affects PRD sections 1, 2, 9, 14, and 16: fulfilment fail-open, legal state changes, immutable commercial facts, tenant/audit integrity, and the test matrix.
