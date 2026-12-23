-- Fresh, dedicated Humboldt database only. Run as its bootstrap owner.
-- Deliberately outside db/init: do not change historical deployments.
-- Existing roles or an unexpected database fail closed.
BEGIN;
DO $$
BEGIN
    IF current_database() <> 'humboldt' THEN
        RAISE EXCEPTION 'Expected dedicated humboldt database';
    END IF;
END
$$;

CREATE ROLE humboldt_research NOLOGIN NOSUPERUSER NOCREATEDB
    NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;

REVOKE CONNECT, TEMPORARY, CREATE ON DATABASE humboldt FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE humboldt TO humboldt_research;
GRANT USAGE ON SCHEMA core, gov, gis, audit TO humboldt_research;

-- Only projected columns needed by the initial structured research API.
-- Raw payloads, document objects, embeddings, GIS parcels/geometry and
-- ingestion errors/metadata are intentionally not exposed.
GRANT SELECT (id) ON core.documents TO humboldt_research;
GRANT SELECT (id, source_key, name) ON core.sources TO humboldt_research;
GRANT SELECT (
    event_id, body_name, event_date, event_time, location,
    agenda_status, minutes_status, agenda_url, minutes_url,
    video_url, insite_url
) ON gov.meetings TO humboldt_research;
GRANT SELECT (
    event_item_id, meeting_event_id, agenda_number, agenda_sequence,
    title, agenda_note, minutes_note, action_name, action_text
) ON gov.agenda_items TO humboldt_research;
GRANT SELECT (object_id) ON gis.residential_zoning TO humboldt_research;
GRANT SELECT (
    id, source_id, started_at, finished_at, status, records_seen, records_written
) ON audit.ingest_runs TO humboldt_research;

-- Defensive defaults, not an authorization boundary or hard resource cap.
ALTER ROLE humboldt_research IN DATABASE humboldt
    SET default_transaction_read_only TO on;
ALTER ROLE humboldt_research IN DATABASE humboldt
    SET statement_timeout TO '5s';
ALTER ROLE humboldt_research IN DATABASE humboldt
    SET lock_timeout TO '2s';
COMMIT;
