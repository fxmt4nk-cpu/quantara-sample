# Quantara v0.2 — Repository Governance

## 1. Repository Authority

Repository owner:
- JAY / @fxmt4nk-cpu

The founder retains final authority over:
- production deployment
- live trading activation
- autonomous trading activation
- capital allocation
- broker connections
- risk-limit changes
- emergency shutdown
- major architectural changes

## 2. Branch Policy

`master` is the primary integration branch.

Until GitHub plan capabilities permit branch protection for this private
repository, local CI, pre-commit hooks, review discipline, and clean-history
requirements remain mandatory.

No force-pushes should be used on `master`.

## 3. Pull Requests

Production-impacting changes should be reviewed before integration.

Every significant change should have:
- a clear purpose
- tests appropriate to the change
- documentation when architecture or behavior changes
- passing CI
- no exposed credentials or secrets

## 4. Versioning

Quantara follows semantic versioning:

MAJOR.MINOR.PATCH

Examples:
- `v0.2.0`
- `v0.2.1`
- `v0.3.0`

Development versions may use the `0.x` series.

Tags are immutable release references and must correspond to reviewed commits.

## 5. AI Coding Agents

AI coding agents may:
- inspect repository code
- propose architecture
- write implementation code
- write tests
- refactor code
- update documentation
- analyze CI failures
- prepare research or development artifacts

AI coding agents must not independently:
- obtain or expose secrets
- modify broker credentials
- activate live trading
- enable autonomous trading
- change hard risk limits
- bypass safety gates
- disable kill switches
- authorize capital movement
- deploy unreviewed production trading changes
- override founder authority

AI-generated changes remain subject to the same testing, review, security,
and deployment requirements as human-written changes.

## 6. Trading-Critical Code

Changes affecting:
- Risk Engine
- Execution Gateway
- Broker Adapters
- Reconciliation
- Prop/Funded Account Rules
- Kill Switches
- Capital controls

require explicit validation before production use.

## 7. Release Gate

A release must not be considered production-ready until:
- tests pass
- static checks pass
- build succeeds
- security considerations are reviewed
- dependencies are reviewed
- relevant documentation is updated
- production-impacting behavior is validated
- founder authorization is obtained where required

## 8. Emergency Changes

Emergency changes must prioritize:

STOP NEW RISK
→ PRESERVE EVIDENCE
→ RECONCILE
→ ALERT
→ RECOVER
→ VALIDATE
→ RESUME

Emergency status does not authorize bypassing evidence preservation or
risk controls.

## 9. Dependency Policy

New dependencies must provide measurable architectural value and undergo
license, security, maintenance, and compatibility review.

No dependency is added merely because it is popular.

## 10. Production Principle

Research and development may be highly autonomous.

Capital movement and live execution remain deterministic, auditable, and
explicitly authorized according to the Quantara autonomy ladder.
