# ADR-30: Telegram Alerting

## Status
Accepted

## Context
Live trading on a 24/7 dedicated VPS requires asynchronous, immediate notification to the human operator (JAY) for critical system events without polling log files manually.

## Decision
Use Telegram as the primary medium for critical operational alerts. A dedicated Telegram Bot will dispatch messages asynchronously. 

## Alerts Scope
- Risk limits triggered (e.g., hard drawdown).
- Kill-switch activation.
- Repeated connection failures or UNKNOWN state unrecoverable events.

## Consequences
- Need to securely store Telegram Bot Token and Chat ID (linked to ADR-29).
- Alert delivery must not block the main trading execution thread (async dispatch).
