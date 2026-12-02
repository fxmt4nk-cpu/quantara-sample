# Quantara Security Policy

## Scope

This policy applies to the Quantara v0.2 repository and its development,
research, trading, infrastructure, and deployment components.

## Reporting a Security Issue

Do not disclose security vulnerabilities, credentials, API keys, broker
credentials, private data, or exploitable details in public issues.

Report security concerns privately to the repository owner through GitHub's
private security reporting mechanism when available.

## Credentials

Secrets must never be committed to the repository.

Use environment variables, secret managers, or deployment-specific secret
storage for credentials and API keys.

## Trading Safety

Security incidents affecting trading infrastructure must follow Quantara's
failure policy:

STOP NEW RISK → PRESERVE EVIDENCE → RECONCILE → ALERT → RECOVER

No security issue may be bypassed merely to keep trading operational.

## Dependency and Supply-Chain Security

Dependencies and GitHub Actions must be reviewed for security, licensing,
maintenance, and architectural suitability before production use.

## Production Changes

Security-sensitive production changes require explicit review and must be
validated before deployment.

## Founder Authority

JAY / @fxmt4nk-cpu retains final authority over security-sensitive production
decisions and emergency shutdown actions.
