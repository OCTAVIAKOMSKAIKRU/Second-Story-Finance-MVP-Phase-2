-- =====================================================================
-- SECOND STORY FINANCE - LEDGER AUDIT (READ ONLY)
-- Version 1.0 · schema: users, user_sessions, documents, transactions, user_rules, receipts
--
-- Purpose  Check that the stored ledger obeys the app's rules before any
--          figure from it is trusted, then report the KPIs the app shows,
--          computed the same way, so the two can be compared.
-- Rules    Mirrors logic/validation.py and logic/categorize.py:
--          - income  = credits categorised 'Monthly Income' only.
--            A category is a label, not proof of income.
--          - 'Other Credits' are shown separately, never as income.
--          - set aside (not spending) = Internal Transfer, Credit Card Payment,
--            Emergency Fund; 'Payment Reversal' credits net against spending.
-- Safety   No INSERT, UPDATE, DELETE or DDL anywhere in this file.
--          The read-only transaction below makes MySQL refuse data changes
--          to tables, but it does NOT block DDL (ALTER/DROP commit implicitly).
--          Keep schema changes in migrate_phase2b.py, never in this file.
--          Results can contain personal data: do not export or share them.
-- Run      MySQL Workbench: set the connection's Default Schema (or the USE
--          line below), then Query > Execute All (Ctrl+Shift+Enter).
--          Each query opens its own result tab.
-- Status   PASS = as expected · FAIL = breaks a ledger rule, fix before
--          trusting KPIs · WARN = likely noise, review · INFO = context only.
-- =====================================================================

-- USE your_database_name;          -- only if Default Schema is not set

SET @audit_user := NULL;            -- NULL = all users, or a user_id to scope every check and KPI

SET SESSION TRANSACTION READ ONLY;
START TRANSACTION READ ONLY;

-- ---------------------------------------------------------------------
-- A. ENVIRONMENT AND STRUCTURE
-- ---------------------------------------------------------------------

-- A1. Server, selected database (must not be NULL), scope
SELECT VERSION() AS mysql_version, DATABASE() AS selected_database,
       COALESCE(@audit_user, 'all users') AS audit_scope, NOW() AS audited_at;

-- A2. Database character set and collation
SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME
FROM information_schema.SCHEMATA
WHERE SCHEMA_NAME = DATABASE();

-- A3. Tables, engines, approximate rows (TABLE_ROWS is an estimate for InnoDB)
SELECT TABLE_NAME, ENGINE, TABLE_COLLATION, CREATE_TIME, TABLE_ROWS AS approx_rows
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'
ORDER BY TABLE_NAME;

-- A4. Columns and types
SELECT TABLE_NAME, ORDINAL_POSITION, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY, COLUMN_DEFAULT, EXTRA
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
ORDER BY TABLE_NAME, ORDINAL_POSITION;

-- A5. Foreign keys
SELECT TABLE_NAME, COLUMN_NAME, CONSTRAINT_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
FROM information_schema.KEY_COLUMN_USAGE
WHERE TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL
ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION;

-- A6. Indexes and uniqueness
SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, INDEX_TYPE
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA = DATABASE()
ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX;

-- ---------------------------------------------------------------------
-- B. VOLUMES (scoped by @audit_user where the table has user_id)
-- ---------------------------------------------------------------------

-- B1. Row counts per table
SELECT 'users' AS table_name, COUNT(*) AS rows_in_scope FROM users WHERE @audit_user IS NULL OR user_id = @audit_user
UNION ALL SELECT 'user_sessions (reserved, unused by app)', COUNT(*) FROM user_sessions WHERE @audit_user IS NULL OR user_id = @audit_user
UNION ALL SELECT 'documents: statements', COUNT(*) FROM documents WHERE file_type = 'statement' AND (@audit_user IS NULL OR user_id = @audit_user)
UNION ALL SELECT 'documents: receipts', COUNT(*) FROM documents WHERE file_type = 'receipt' AND (@audit_user IS NULL OR user_id = @audit_user)
UNION ALL SELECT 'transactions', COUNT(*) FROM transactions WHERE @audit_user IS NULL OR user_id = @audit_user
UNION ALL SELECT 'receipts (reserved, unused by app)', COUNT(*) FROM receipts WHERE @audit_user IS NULL OR user_id = @audit_user;

-- B2. Ledger coverage per user: how much history each person has
SELECT t.user_id, COUNT(*) AS transactions, COUNT(DISTINCT t.doc_id) AS statements,
       MIN(t.date) AS first_date, MAX(t.date) AS last_date,
       COUNT(DISTINCT DATE_FORMAT(t.date, '%Y-%m')) AS months_covered
FROM transactions t
WHERE @audit_user IS NULL OR t.user_id = @audit_user
GROUP BY t.user_id
ORDER BY t.user_id;

-- ---------------------------------------------------------------------
-- C. RULE SCORECARD - one row per check, same columns for every check
--    Fix every FAIL before reading section D.
-- ---------------------------------------------------------------------
SELECT check_id, area, check_name, observed, expected,
       CASE WHEN observed = expected THEN 'PASS' ELSE severity END AS status,
       action_if_not_pass
FROM (
    -- Structure
    SELECT 'C01' AS check_id, 'Structure' AS area, 'Per-user unique key uq_user_tx (user_id, tx_hash) present' AS check_name, 'FAIL' AS severity,
           (SELECT COUNT(*) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'transactions'
              AND INDEX_NAME = 'uq_user_tx' AND COLUMN_NAME IN ('user_id', 'tx_hash')) AS observed,
           2 AS expected, 'Run python migrate_phase2b.py (dry run), then --apply after a backup' AS action_if_not_pass
    UNION ALL
    SELECT 'C02', 'Structure', 'Old global unique index tx_hash removed', 'FAIL',
           (SELECT COUNT(*) FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'transactions' AND INDEX_NAME = 'tx_hash'),
           0, 'migrate_phase2b.py replaces it with the per-user key'
    -- Integrity
    UNION ALL
    SELECT 'C03', 'Integrity', 'Transactions without a document', 'FAIL',
           (SELECT COUNT(*) FROM transactions WHERE doc_id IS NULL AND (@audit_user IS NULL OR user_id = @audit_user)),
           0, 'Legacy rows: cannot be deleted from the Vault; review before any cleanup'
    UNION ALL
    SELECT 'C04', 'Integrity', 'Transaction owner differs from its document owner', 'FAIL',
           (SELECT COUNT(*) FROM transactions t JOIN documents d ON d.doc_id = t.doc_id
             WHERE t.user_id <> d.user_id AND (@audit_user IS NULL OR t.user_id = @audit_user)),
           0, 'Tenant isolation breach: stop and investigate before anything else'
    UNION ALL
    SELECT 'C05', 'Integrity', 'Transactions without tx_hash (re-uploads not recognised)', 'FAIL',
           (SELECT COUNT(*) FROM transactions WHERE tx_hash IS NULL AND (@audit_user IS NULL OR user_id = @audit_user)),
           0, 'migrate_phase2b.py --apply backfills them'
    UNION ALL
    SELECT 'C06', 'Integrity', 'Duplicate tx_hash within one user', 'FAIL',
           (SELECT COUNT(*) FROM (SELECT user_id, tx_hash FROM transactions WHERE tx_hash IS NOT NULL AND (@audit_user IS NULL OR user_id = @audit_user)
                                  GROUP BY user_id, tx_hash HAVING COUNT(*) > 1) x),
           0, 'Same line stored twice: totals are overstated'
    UNION ALL
    SELECT 'C07', 'Integrity', 'Same file saved twice by one user', 'FAIL',
           (SELECT COUNT(*) FROM (SELECT user_id, file_hash FROM documents WHERE file_hash IS NOT NULL AND (@audit_user IS NULL OR user_id = @audit_user)
                                  GROUP BY user_id, file_hash HAVING COUNT(*) > 1) x),
           0, 'Keep one copy; Vault delete removes the other with its lines'
    UNION ALL
    SELECT 'C08', 'Integrity', 'Missing or future transaction dates', 'FAIL',
           (SELECT COUNT(*) FROM transactions WHERE (date IS NULL OR date > CURRENT_DATE()) AND (@audit_user IS NULL OR user_id = @audit_user)),
           0, 'Parser or data entry error: check the source statement'
    -- Receipts
    UNION ALL
    SELECT 'C09', 'Receipts', 'Marked matched but no receipt document recorded', 'WARN',
           (SELECT COUNT(*) FROM transactions WHERE receipt_matched = 1 AND receipt_doc_id IS NULL AND (@audit_user IS NULL OR user_id = @audit_user)),
           0, 'Matched before v3 recorded the link: evidence cannot be traced'
    UNION ALL
    SELECT 'C10', 'Receipts', 'Receipt link points to a missing, non-receipt or other user''s document', 'FAIL',
           (SELECT COUNT(*) FROM transactions t LEFT JOIN documents d ON d.doc_id = t.receipt_doc_id
             WHERE t.receipt_doc_id IS NOT NULL AND (d.doc_id IS NULL OR d.file_type <> 'receipt' OR d.user_id <> t.user_id)
               AND (@audit_user IS NULL OR t.user_id = @audit_user)),
           0, 'Broken evidence chain: investigate'
    UNION ALL
    SELECT 'C11', 'Receipts', 'Receipt matched to a credit (money in)', 'FAIL',
           (SELECT COUNT(*) FROM transactions WHERE receipt_matched = 1 AND amount > 0 AND (@audit_user IS NULL OR user_id = @audit_user)),
           0, 'Receipts prove payments only'
    -- Categories
    UNION ALL
    SELECT 'C12', 'Categories', 'Category not recognised by the app', 'FAIL',
           (SELECT COUNT(*) FROM transactions WHERE (@audit_user IS NULL OR user_id = @audit_user) AND category IS NOT NULL
              AND category NOT IN ('Rent & Accommodation','Tax & Government','Groceries & Essentials','Transport & Travel','Health & Insurance',
                                   'Entertainment','Bank Fees','General Spending','Monthly Income','Other Credits','Internal Transfer',
                                   'Credit Card Payment','Payment Reversal','Emergency Fund',
                                   'Internal Transfers','Transfers','Savings Transfer','','Uncategorized','Financial/Admin')),
           0, 'Unknown label: counted as spending but in no named category; recategorise in Reconcile'
    UNION ALL
    SELECT 'C13', 'Categories', 'Income-labelled lines that are money out', 'FAIL',
           (SELECT COUNT(*) FROM transactions WHERE category IN ('Monthly Income','Other Credits') AND amount < 0 AND (@audit_user IS NULL OR user_id = @audit_user)),
           0, 'Wrong sign or wrong label: income is understated'
    -- Noise
    UNION ALL
    SELECT 'C14', 'Noise', 'Running balance breaks inside a statement', 'WARN',
           (SELECT COUNT(*) FROM (
               SELECT t.balance, t.amount,
                      LAG(t.balance) OVER (PARTITION BY t.doc_id ORDER BY t.date, t.id) AS prev_balance
               FROM transactions t
               JOIN documents d ON d.doc_id = t.doc_id AND d.file_type = 'statement'
               WHERE @audit_user IS NULL OR t.user_id = @audit_user) b
            WHERE b.prev_balance IS NOT NULL AND ABS(b.prev_balance + b.amount - b.balance) > 0.01),
           0, 'Usually lines skipped as already in the ledger, or same-day order; real breaks mean a misread amount'
    UNION ALL
    SELECT 'C15', 'Noise', 'Lines stored as unset or legacy category (app re-labels them when read)', 'WARN',
           (SELECT COUNT(*) FROM transactions WHERE (@audit_user IS NULL OR user_id = @audit_user)
              AND (category IS NULL OR category IN ('','Uncategorized','Financial/Admin','Internal Transfers','Transfers','Savings Transfer'))),
           0, 'Section D treats these as unlabelled, so its figures can differ from the app until they are saved in Reconcile'
    UNION ALL
    SELECT 'C16', 'Noise', 'Statements with no stored lines', 'INFO',
           (SELECT COUNT(*) FROM documents d WHERE d.file_type = 'statement' AND (@audit_user IS NULL OR d.user_id = @audit_user)
              AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.doc_id = d.doc_id)),
           0, 'Every line was already in the ledger from another statement; safe to remove from the Vault'
) checks
ORDER BY check_id;

-- ---------------------------------------------------------------------
-- D. KPIs PER USER AND MONTH - same definitions as the app's Reflect step
--    Read only after section C has no FAIL.
-- ---------------------------------------------------------------------
SELECT user_id, month,
       income, other_credits_not_income,
       GREATEST(0, debits - reversals) AS real_spending,
       ROUND(income - GREATEST(0, debits - reversals), 2) AS net_saved,
       CASE WHEN income > 0 THEN ROUND((income - GREATEST(0, debits - reversals)) / income * 100, 1) END AS savings_rate_pct,
       set_aside, reversals AS paid_back_reversals,
       payments, payments_with_receipt,
       CASE WHEN payments > 0 THEN ROUND(payments_with_receipt / payments * 100, 1) END AS receipt_coverage_pct,
       unlabelled_lines,
       CASE WHEN line_count > 0 THEN ROUND((line_count - unlabelled_lines) / line_count * 100, 1) END AS labelled_pct
FROM (
    SELECT user_id, DATE_FORMAT(date, '%Y-%m') AS month,
           COUNT(*) AS line_count,
           ROUND(SUM(CASE WHEN amount > 0 AND category = 'Monthly Income' THEN amount ELSE 0 END), 2) AS income,
           ROUND(SUM(CASE WHEN amount > 0 AND category = 'Other Credits' THEN amount ELSE 0 END), 2) AS other_credits_not_income,
           ROUND(SUM(CASE WHEN amount < 0 AND COALESCE(category, '') NOT IN ('Internal Transfer','Credit Card Payment','Payment Reversal','Emergency Fund')
                          THEN -amount ELSE 0 END), 2) AS debits,
           ROUND(SUM(CASE WHEN amount > 0 AND category = 'Payment Reversal' THEN amount ELSE 0 END), 2) AS reversals,
           ROUND(SUM(CASE WHEN category IN ('Internal Transfer','Credit Card Payment','Emergency Fund') THEN -amount ELSE 0 END), 2) AS set_aside,
           SUM(amount < 0) AS payments,
           SUM(amount < 0 AND receipt_matched = 1) AS payments_with_receipt,
           SUM(category IS NULL OR category IN ('','Uncategorized','Financial/Admin','Internal Transfers','Transfers','Savings Transfer')) AS unlabelled_lines
    FROM transactions
    WHERE @audit_user IS NULL OR user_id = @audit_user
    GROUP BY user_id, DATE_FORMAT(date, '%Y-%m')
) m
ORDER BY user_id, month;

-- D2. Where real spending went (per user, all months), largest first
SELECT user_id, category, ROUND(SUM(-amount), 2) AS spent, COUNT(*) AS line_count
FROM transactions
WHERE amount < 0
  AND COALESCE(category, '') NOT IN ('Internal Transfer','Credit Card Payment','Payment Reversal','Emergency Fund')
  AND (@audit_user IS NULL OR user_id = @audit_user)
GROUP BY user_id, category
ORDER BY user_id, spent DESC;

ROLLBACK;                            -- ends the read-only transaction; nothing was changed
SET SESSION TRANSACTION READ WRITE;  -- restores the session default for later work
