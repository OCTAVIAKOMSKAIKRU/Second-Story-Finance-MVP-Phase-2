-- Second Story Finance: the four datasets. Idempotent (IF NOT EXISTS): changes nothing that already exists.
-- Run in the Finance project only (setup/README.md step 2):
--   bq query --project_id="$FINANCE_PROJECT" --location=africa-south1 --use_legacy_sql=false < setup/01_datasets.sql
-- Retention follows warehouse/README.md (standard S6). Data stays in South Africa (africa-south1).

CREATE SCHEMA IF NOT EXISTS finance_raw
OPTIONS (location = 'africa-south1', default_partition_expiration_days = 400,
         description = 'Finance events as Pub/Sub wrote them. Written only by the Pub/Sub BigQuery subscription.',
         labels = [('brand', 'finance'), ('layer', 'raw')]);

-- Events keep 400 days (set on the table); sessions and users about 25 months.
CREATE SCHEMA IF NOT EXISTS finance_core
OPTIONS (location = 'africa-south1', default_partition_expiration_days = 760,
         description = 'Finance events, sessions and users (pseudonymous). Written only by Dataform.',
         labels = [('brand', 'finance'), ('layer', 'core')]);

-- No expiry: daily counts with no user_key and no money (a decision in warehouse/README.md).
CREATE SCHEMA IF NOT EXISTS finance_marts
OPTIONS (location = 'africa-south1',
         description = 'What the Finance dashboard reads. Written only by Dataform.',
         labels = [('brand', 'finance'), ('layer', 'marts')]);

CREATE SCHEMA IF NOT EXISTS finance_assertions
OPTIONS (location = 'africa-south1', default_table_expiration_days = 30,
         description = 'Dataform assertion views for Finance: any row is a failed check.',
         labels = [('brand', 'finance'), ('layer', 'assertions')]);
