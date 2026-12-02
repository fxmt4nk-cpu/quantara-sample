-- QUANTARA FOUNDER APPROVAL PENDING
-- Remediation script to disable non-production (dogfood/test) enrollments on QUANTARA_PAPER_V2
-- DO NOT EXECUTE WITHOUT FOUNDER (JAY) AUTHORIZATION

BEGIN;

-- 1. Deactivate non-production dogfood strategies enrolled in QUANTARA_PAPER_V2
UPDATE trading.enrolled_strategies
SET active = FALSE
WHERE account_id = 'a0000000-0000-4000-8000-000000000002'::uuid
  AND origin IN ('test', 'dogfood');

-- 2. Audit log of deactivated entries
SELECT strategy_id, account_id, origin, enrolled_by, active
FROM trading.enrolled_strategies
WHERE account_id = 'a0000000-0000-4000-8000-000000000002'::uuid
  AND origin IN ('test', 'dogfood');

COMMIT;
