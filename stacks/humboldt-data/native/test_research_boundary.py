"""CI-only integration test against a disposable initialized database."""
import os
import psycopg
from fastapi.testclient import TestClient
from humboldt_etl import research_api

client = TestClient(research_api.app)
health = client.get("/health")
assert health.status_code == 200, health.status_code
assert health.json()["meetings"] == 1
assert health.json()["agenda_items"] == 1
meetings = client.get("/v1/meetings", params={"days_back": 7, "limit": 1})
assert meetings.status_code == 200
assert meetings.json()[0]["event_id"] == 900001
agenda = client.get("/v1/agenda/search", params={"q": "Synthetic fixture"})
assert agenda.status_code == 200
assert agenda.json()[0]["event_item_id"] == 900002
runs = client.get("/v1/ingest-runs")
assert runs.status_code == 200
assert len(runs.json()) == 1
assert "error_message" not in runs.json()[0]
assert "metadata" not in runs.json()[0]
assert client.get("/v1/zoning").status_code == 404
assert client.get("/v1/meetings", params={"limit": 201}).status_code == 422
assert client.get("/v1/agenda/search", params={"q": "x"}).status_code == 422

# Deliberately turn off the read-only transaction default in this test:
# the database grants themselves must deny access, not merely the API.
for sql in (
    "SELECT raw FROM gov.meetings",
    "SELECT metadata FROM core.documents",
    "SELECT error_message FROM audit.ingest_runs",
    "SELECT parcel FROM gis.residential_zoning",
    "SELECT content FROM search.document_chunks",
    "UPDATE gov.meetings SET body_name = 'denied'",
    "DELETE FROM gov.agenda_items",
    "INSERT INTO core.sources (source_key, name, source_type) VALUES ('denied','denied','denied')",
    "CREATE TABLE public.denied (id integer)",
    "CREATE TEMP TABLE denied (id integer)",
    "SET ROLE humboldt_admin",
):
    with psycopg.connect(
        host="db", dbname="humboldt", user="humboldt_research",
        password=os.environ["RESEARCH_DB_PASSWORD"],
        options="-c default_transaction_read_only=off",
        connect_timeout=5,
    ) as conn:
        try:
            conn.execute(sql)
        except psycopg.errors.InsufficientPrivilege:
            conn.rollback()
        else:
            conn.rollback()
            raise AssertionError("Unexpected permission: " + sql)
print("Structured research API and database privilege checks passed")
