-- Onboarding funnel: read-only, counts only (no usernames, amounts, descriptions or ids).
-- Each row is one step a new account takes, for accounts created in the last 90 days, with how many of them reached
-- it. Read it top to bottom: the biggest drop between two rows is where onboarding loses people.
--   mysql -h <host> -u <user> -p <database> < deploy/funnel.sql
-- It counts what the database already records, so it covers every account, with or without analytics consent.
-- With few accounts (fewer than about 20 per row) treat the percentages as anecdotes, not rates.
SET @since = NOW() - INTERVAL 90 DAY;
SET @created = (SELECT COUNT(*) FROM users WHERE created_at >= @since);

SELECT step, reached, accounts, ROUND(100 * accounts / NULLIF(@created, 0), 1) AS pct_of_created FROM (
SELECT 1 AS step, 'Account created' AS reached, @created AS accounts
UNION ALL
SELECT 2, 'Started adding the second lock (authenticator key made, or a passkey)',
       (SELECT COUNT(*) FROM users u WHERE u.created_at >= @since
          AND (u.totp_secret_enc IS NOT NULL OR EXISTS (SELECT 1 FROM passkeys p WHERE p.user_id = u.user_id)))
UNION ALL
SELECT 3, 'Second lock on (authenticator confirmed, or a passkey)',
       (SELECT COUNT(*) FROM users u WHERE u.created_at >= @since
          AND (u.totp_enabled_at IS NOT NULL OR EXISTS (SELECT 1 FROM passkeys p WHERE p.user_id = u.user_id)))
UNION ALL
SELECT 4, 'First statement saved',
       (SELECT COUNT(*) FROM users u WHERE u.created_at >= @since
          AND EXISTS (SELECT 1 FROM documents d WHERE d.user_id = u.user_id AND d.file_type = 'statement'))
UNION ALL
SELECT 5, 'Income confirmed (a rule that counts a payer as Monthly Income)',
       (SELECT COUNT(*) FROM users u WHERE u.created_at >= @since
          AND EXISTS (SELECT 1 FROM user_rules r WHERE r.user_id = u.user_id AND r.category = 'Monthly Income'))
UNION ALL
SELECT 6, 'Came back with a second statement on a later day',
       (SELECT COUNT(*) FROM users u WHERE u.created_at >= @since
          AND (SELECT COUNT(DISTINCT DATE(d.upload_date)) FROM documents d
               WHERE d.user_id = u.user_id AND d.file_type = 'statement') >= 2)
UNION ALL
SELECT 7, 'Matched a receipt to a statement line',
       (SELECT COUNT(*) FROM users u WHERE u.created_at >= @since
          AND EXISTS (SELECT 1 FROM transactions t WHERE t.user_id = u.user_id AND t.receipt_matched = 1))
) f
ORDER BY step;

-- Where people are stuck right now (all accounts, any age):
SELECT 'Authenticator setup started but never confirmed (the code did not match)' AS stuck,
       (SELECT COUNT(*) FROM users WHERE totp_secret_enc IS NOT NULL AND totp_enabled_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM passkeys p WHERE p.user_id = users.user_id)) AS accounts
UNION ALL
SELECT 'Second lock on, but no statement saved yet',
       (SELECT COUNT(*) FROM users u WHERE (u.totp_enabled_at IS NOT NULL
                                            OR EXISTS (SELECT 1 FROM passkeys p WHERE p.user_id = u.user_id))
          AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.user_id = u.user_id AND d.file_type = 'statement'))
UNION ALL
SELECT 'Statements saved, but no income confirmed (Reflect shows no income)',
       (SELECT COUNT(*) FROM users u
          WHERE EXISTS (SELECT 1 FROM documents d WHERE d.user_id = u.user_id AND d.file_type = 'statement')
          AND NOT EXISTS (SELECT 1 FROM user_rules r WHERE r.user_id = u.user_id AND r.category = 'Monthly Income'));
