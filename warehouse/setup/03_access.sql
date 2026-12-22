-- Dataset-level access (setup/README.md step 6). Least privilege per dataset (standard S3).
-- Replace the placeholders in a local copy only; never commit the filled-in file:
--   PUBSUB_AGENT = service-<PROJECT_NUMBER>@gcp-sa-pubsub.iam.gserviceaccount.com   (Google-managed)
--   DATAFORM_SA  = the service account Dataform runs as (step 7)
--   DASHBOARD_SA = the identity the embedded dashboard reads with (only once it exists)
-- bq query --project_id="$FINANCE_PROJECT" --location=africa-south1 --use_legacy_sql=false < 03_access.sql

-- Pub/Sub writes the landing table, and nothing else.
GRANT `roles/bigquery.dataEditor` ON SCHEMA finance_raw TO "serviceAccount:PUBSUB_AGENT";

-- Dataform reads raw and writes what it builds.
GRANT `roles/bigquery.dataViewer` ON SCHEMA finance_raw        TO "serviceAccount:DATAFORM_SA";
GRANT `roles/bigquery.dataEditor` ON SCHEMA finance_core       TO "serviceAccount:DATAFORM_SA";
GRANT `roles/bigquery.dataEditor` ON SCHEMA finance_marts      TO "serviceAccount:DATAFORM_SA";
GRANT `roles/bigquery.dataEditor` ON SCHEMA finance_assertions TO "serviceAccount:DATAFORM_SA";

-- The dashboard reads marts only (standard C3). Uncomment when it exists.
-- GRANT `roles/bigquery.dataViewer` ON SCHEMA finance_marts TO "serviceAccount:DASHBOARD_SA";
