-- The landing table the Pub/Sub subscription writes to (README step 4). Idempotent.
--   bq query --project_id="$FINANCE_PROJECT" --location=africa-south1 --use_legacy_sql=false < 02_raw_events.sql
-- Column names match the JSON the app publishes (2sc_finance_mvp/logic/analytics.py); the first four are the
-- subscription's metadata columns (--write-metadata). All NULLABLE, so a bad message is kept and caught by
-- assert_finance_events instead of being refused by the subscription.

CREATE TABLE IF NOT EXISTS finance_raw.events (
  subscription_name STRING   OPTIONS (description = 'Pub/Sub metadata'),
  message_id        STRING   OPTIONS (description = 'Pub/Sub metadata: unique per message'),
  publish_time      TIMESTAMP OPTIONS (description = 'Pub/Sub metadata: when Pub/Sub received it, UTC. Partition column'),
  attributes        JSON     OPTIONS (description = 'Pub/Sub metadata: message attributes (none sent)'),
  event_id          STRING   OPTIONS (description = 'UUID from the app; de-duplication key'),
  event_name        STRING   OPTIONS (description = 'One of EVENTS in includes/finance.js'),
  event_ts          TIMESTAMP OPTIONS (description = 'When it happened, app server clock, UTC'),
  product           STRING   OPTIONS (description = 'Always finance'),
  anonymous_id      STRING   OPTIONS (description = 'Random per browser session; never stored with the user'),
  user_key          STRING   OPTIONS (description = 'HMAC-SHA256 of the user id with a pepper the app holds'),
  session_hint      STRING   OPTIONS (description = 'Unused'),
  consent_version   STRING   OPTIONS (description = 'Consent text version the user accepted'),
  properties        JSON     OPTIONS (description = 'Allowed keys only: EVENTS in includes/finance.js')
)
PARTITION BY DATE(publish_time)
CLUSTER BY event_name
OPTIONS (
  require_partition_filter = TRUE,
  partition_expiration_days = 400,
  description = 'Finance product events, as landed. Counts and fixed words only; the Finance ledger never comes here.',
  labels = [('brand', 'finance'), ('layer', 'raw')]
);
