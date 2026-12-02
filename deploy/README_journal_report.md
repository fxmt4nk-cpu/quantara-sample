# Daily trade journal report

The timer sends a JSON attachment containing all `trading.executions`,
`trading.order_events`, and `trading.reconciliation_events` rows from the
preceding 24 hours, including causal IDs and linked strategy/order metadata
where available. MT5 exit rows without a linked strategy remain unattributed;
the report does not infer a reason for the trade. Linked orders include their
recorded setup rationale and raw broker exit reason when available. The report
also summarizes attributed strategy/symbol/side cohorts over 90 days. Cohorts
with fewer than 20 outcomes are not given recommendations; larger losing
cohorts are flagged for human review, never automatic strategy changes.
The timer runs at 23:11 IST (17:41 UTC); report intervals use UTC.
Executions are windowed by journal-ingestion time so delayed MT5 reconciliation
is not omitted; pre-migration rows fall back to their broker fill time.
After a failure, the same pending interval is retried next run; if a run was
missed, the next report includes all records since the last confirmed delivery.
Each interval has a stable report ID. Telegram does not support idempotency keys,
so a timeout after Telegram accepts a document can still produce a visible
duplicate on the next retry.

Before enabling it, configure these variables in `/opt/quantara/.env.live`:

```text
QUANTARA_DATABASE_URL=...
TELEGRAM_STATUS_BOT_TOKEN=...
TELEGRAM_LOGS_CHANNEL_ID=...
```

The bot must be an administrator of the private logs channel, and the database
URL should use the existing read-only `quantara_app` role, which has `SELECT`
access to the trading journal and order tables.
Before enabling the report, apply pending migrations through the approved
database migration process; the report requires schema through `0012_mt5_trade_attribution`.
The 90-day analysis includes only closed positions with durable strategy
attribution and combines partial exits into one position outcome.
Install and enable the units on the host:

```bash
sudo install -m 0644 deploy/quantara-journal-report.service /etc/systemd/system/
sudo install -m 0644 deploy/quantara-journal-report.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now quantara-journal-report.timer
systemctl list-timers quantara-journal-report.timer
```

To send a report manually once, use:

```bash
sudo systemctl start quantara-journal-report.service
```

The Telegram client retries explicit rate-limit responses up to two times.
Ambiguous network failures are not retried automatically because Telegram
does not provide an idempotency key; the attachment includes a stable report ID
to help identify a duplicate if a delivery outcome is uncertain.

Failures are reported by the service in
`journalctl -u quantara-journal-report.service`; successful sends are logged
there as well.
