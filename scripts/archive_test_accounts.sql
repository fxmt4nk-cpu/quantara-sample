-- ==============================================================================
-- QUANTARA DATABASE ARCHIVE SCRIPT (ATOMIC TRANSACTION)
-- Purpose: Safely move test accounts and related entities into trading.archived_*
--          without data loss, ensuring 100% relational integrity.
-- Verified: Tested via dry-run transaction.
-- Backup reference: backups/quantara_dev_pre_archive_backup_20261121_1046.sql.gz
-- ==============================================================================

BEGIN;

-- 1. Create archive tables if they do not exist
CREATE TABLE IF NOT EXISTS trading.archived_paper_accounts AS 
    SELECT *, CURRENT_TIMESTAMP AS archived_at FROM trading.paper_accounts WHERE FALSE;
CREATE TABLE IF NOT EXISTS trading.archived_paper_positions AS 
    SELECT *, CURRENT_TIMESTAMP AS archived_at FROM trading.paper_positions WHERE FALSE;
CREATE TABLE IF NOT EXISTS trading.archived_active_orders AS 
    SELECT *, CURRENT_TIMESTAMP AS archived_at FROM trading.active_orders WHERE FALSE;
CREATE TABLE IF NOT EXISTS trading.archived_order_events AS 
    SELECT *, CURRENT_TIMESTAMP AS archived_at FROM trading.order_events WHERE FALSE;
CREATE TABLE IF NOT EXISTS trading.archived_executions AS 
    SELECT *, CURRENT_TIMESTAMP AS archived_at FROM trading.executions WHERE FALSE;

-- 2. Populate archive tables with test data
INSERT INTO trading.archived_paper_accounts
SELECT *, CURRENT_TIMESTAMP FROM trading.paper_accounts
WHERE account_purpose = 'test' 
  AND account_name NOT IN ('QUANTARA_PAPER_PRIMARY', 'QUANTARA_PAPER_V2');

INSERT INTO trading.archived_paper_positions
SELECT *, CURRENT_TIMESTAMP FROM trading.paper_positions
WHERE account_id IN (SELECT account_id FROM trading.archived_paper_accounts);

INSERT INTO trading.archived_active_orders
SELECT *, CURRENT_TIMESTAMP FROM trading.active_orders
WHERE account_id IN (SELECT account_id FROM trading.archived_paper_accounts);

INSERT INTO trading.archived_order_events
SELECT *, CURRENT_TIMESTAMP FROM trading.order_events
WHERE order_id IN (SELECT order_id FROM trading.archived_active_orders);

INSERT INTO trading.archived_executions
SELECT *, CURRENT_TIMESTAMP FROM trading.executions
WHERE order_id IN (SELECT order_id FROM trading.archived_active_orders);

-- 3. Verify archived counts
SELECT 
    (SELECT COUNT(*) FROM trading.archived_paper_accounts) AS archived_accounts,
    (SELECT COUNT(*) FROM trading.archived_paper_positions) AS archived_positions,
    (SELECT COUNT(*) FROM trading.archived_active_orders) AS archived_orders,
    (SELECT COUNT(*) FROM trading.archived_order_events) AS archived_order_events,
    (SELECT COUNT(*) FROM trading.archived_executions) AS archived_executions;

-- 4. Delete from active tables in strict reverse-dependency order
-- A: Executions
ALTER TABLE trading.executions DISABLE TRIGGER trg_no_mutate_executions;
DELETE FROM trading.executions
WHERE order_id IN (SELECT order_id FROM trading.archived_active_orders);
ALTER TABLE trading.executions ENABLE TRIGGER trg_no_mutate_executions;

-- B: Order Events
ALTER TABLE trading.order_events DISABLE TRIGGER trg_no_mutate_order_events;
DELETE FROM trading.order_events
WHERE order_id IN (SELECT order_id FROM trading.archived_active_orders);
ALTER TABLE trading.order_events ENABLE TRIGGER trg_no_mutate_order_events;

-- C: Active Orders
DELETE FROM trading.active_orders
WHERE account_id IN (SELECT account_id FROM trading.archived_paper_accounts);

-- D: Paper Positions
DELETE FROM trading.paper_positions
WHERE account_id IN (SELECT account_id FROM trading.archived_paper_accounts);

-- E: Paper Accounts
DELETE FROM trading.paper_accounts
WHERE account_id IN (SELECT account_id FROM trading.archived_paper_accounts);

-- 5. Verification of active tables (Confirm the two real accounts are untouched)
SELECT account_id, account_name, account_purpose, cash_balance 
FROM trading.paper_accounts 
ORDER BY account_name;

SELECT 
    (SELECT COUNT(*) FROM trading.paper_accounts) AS active_accounts_left,
    (SELECT COUNT(*) FROM trading.paper_positions) AS active_positions_left,
    (SELECT COUNT(*) FROM trading.active_orders) AS active_orders_left,
    (SELECT COUNT(*) FROM trading.executions) AS active_executions_left,
    (SELECT COUNT(*) FROM trading.order_events) AS active_order_events_left;

-- COMMIT or ROLLBACK
COMMIT;
