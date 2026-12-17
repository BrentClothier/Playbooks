#!/usr/bin/env bash
# Fresh cluster initialization only; do not use to reset an existing database.
set -euo pipefail
: "Required private environment variables"
test -n "$HUMBOLDT_INGEST_PASSWORD"
test -n "$HUMBOLDT_READER_PASSWORD"
test "$POSTGRES_USER" = humboldt_admin
test "$POSTGRES_DB" = humboldt
test "$POSTGRES_PASSWORD" != "$HUMBOLDT_INGEST_PASSWORD"
test "$POSTGRES_PASSWORD" != "$HUMBOLDT_READER_PASSWORD"
test "$HUMBOLDT_INGEST_PASSWORD" != "$HUMBOLDT_READER_PASSWORD"

psql -X -q --set=ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv ingest_password HUMBOLDT_INGEST_PASSWORD
\getenv reader_password HUMBOLDT_READER_PASSWORD
BEGIN;
SET LOCAL password_encryption = 'scram-sha-256';
CREATE ROLE humboldt_ingest LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'ingest_password';
CREATE ROLE humboldt_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'reader_password';
REVOKE ALL ON DATABASE humboldt FROM PUBLIC;
GRANT CONNECT ON DATABASE humboldt TO humboldt_ingest, humboldt_reader;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO humboldt_ingest, humboldt_reader;
GRANT USAGE ON SCHEMA core, gov, gis, audit TO humboldt_reader;
GRANT SELECT ON core.sources, core.documents, gov.meetings, gov.agenda_items,
    gov.agenda_item_attachments, gis.residential_zoning, audit.ingest_runs
    TO humboldt_reader;
GRANT USAGE ON SCHEMA core, gov, gis, audit, raw, search TO humboldt_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA core, gov, gis, audit, raw, search
    TO humboldt_ingest;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA core, gov, gis, audit, raw, search
    TO humboldt_ingest;
ALTER ROLE humboldt_reader IN DATABASE humboldt SET default_transaction_read_only = on;
ALTER ROLE humboldt_reader IN DATABASE humboldt SET statement_timeout = '15s';
ALTER ROLE humboldt_reader IN DATABASE humboldt SET lock_timeout = '3s';
COMMIT;
SQL
