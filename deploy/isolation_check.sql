-- Account isolation check: read-only, returns counts only (no usernames, amounts or descriptions).
-- Every row should show violations = 0. Run against any environment, e.g.:
--   mysql -h <host> -u <user> -p <database> < deploy/isolation_check.sql
-- Ledger-proof style (STANDARDS.md section L): "zero violations out of N".
SELECT 'usernames unique (case-insensitive)' AS check_name,
       (SELECT COUNT(*) FROM (SELECT LOWER(username) u FROM users GROUP BY LOWER(username) HAVING COUNT(*) > 1) d) AS violations,
       (SELECT COUNT(*) FROM users) AS out_of
UNION ALL
SELECT 'statement lines unique per account, not across accounts (no UNIQUE on tx_hash alone)',
       (SELECT COUNT(*) FROM (SELECT index_name FROM information_schema.statistics
                              WHERE table_schema = DATABASE() AND table_name = 'transactions' AND non_unique = 0
                              GROUP BY index_name HAVING COUNT(*) = 1 AND MAX(column_name) = 'tx_hash') d),
       (SELECT COUNT(DISTINCT index_name) FROM information_schema.statistics
        WHERE table_schema = DATABASE() AND table_name = 'transactions' AND non_unique = 0)
UNION ALL
SELECT 'passkey handles unique',
       (SELECT COUNT(*) FROM (SELECT webauthn_handle FROM users WHERE webauthn_handle IS NOT NULL
                              GROUP BY webauthn_handle HAVING COUNT(*) > 1) d),
       (SELECT COUNT(*) FROM users WHERE webauthn_handle IS NOT NULL)
UNION ALL
SELECT 'passkeys belong to one account',
       (SELECT COUNT(*) FROM (SELECT credential_hash FROM passkeys GROUP BY credential_hash HAVING COUNT(DISTINCT user_id) > 1) d),
       (SELECT COUNT(*) FROM passkeys)
UNION ALL
SELECT 'transactions in a statement of the same account',
       (SELECT COUNT(*) FROM transactions t JOIN documents d ON d.doc_id = t.doc_id WHERE d.user_id <> t.user_id),
       (SELECT COUNT(*) FROM transactions WHERE doc_id IS NOT NULL)
UNION ALL
SELECT 'receipts matched within the same account',
       (SELECT COUNT(*) FROM transactions t JOIN documents d ON d.doc_id = t.receipt_doc_id WHERE d.user_id <> t.user_id),
       (SELECT COUNT(*) FROM transactions WHERE receipt_doc_id IS NOT NULL)
UNION ALL
SELECT 'transactions with an owner',
       (SELECT COUNT(*) FROM transactions t LEFT JOIN users u ON u.user_id = t.user_id WHERE u.user_id IS NULL),
       (SELECT COUNT(*) FROM transactions)
UNION ALL
SELECT 'recovery codes with an owner',
       (SELECT COUNT(*) FROM recovery_codes r LEFT JOIN users u ON u.user_id = r.user_id WHERE u.user_id IS NULL),
       (SELECT COUNT(*) FROM recovery_codes)
UNION ALL
SELECT 'unused recovery codes only on locked accounts',
       (SELECT COUNT(*) FROM recovery_codes r JOIN users u ON u.user_id = r.user_id
        WHERE r.used_at IS NULL AND u.totp_enabled_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM passkeys p WHERE p.user_id = u.user_id)),
       (SELECT COUNT(*) FROM recovery_codes WHERE used_at IS NULL)
UNION ALL
SELECT 'rules with an owner',
       (SELECT COUNT(*) FROM user_rules r LEFT JOIN users u ON u.user_id = r.user_id WHERE u.user_id IS NULL),
       (SELECT COUNT(*) FROM user_rules);
