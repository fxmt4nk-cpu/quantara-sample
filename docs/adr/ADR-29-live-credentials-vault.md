# ADR-29: Live Credentials Vault

## Status
Accepted

## Context
Moving from paper trading to live capital exposes the system to real financial risk. Hardcoded or loosely stored API credentials (API keys, secrets, access tokens) present an unacceptable security vector.

## Decision
Implement a dedicated `Vault` mechanism for all live credentials. The AI agent and standard logging systems will have zero visibility into raw credential material. The application will load secrets via environment variables or encrypted secrets files exclusively at runtime boundary nodes.

## Consequences
- Requires strict operational discipline: no secrets committed to version control.
- Logging filters must guarantee credentials are redacted.
- Secures real funds from unauthorized execution endpoints.
