# Native Humboldt research boundary — first rebuild stage

This is a candidate for a fresh dedicated database, not a deployment or a
migration of the previous VM. Preserve the existing S3 objects and any
recoverable database archives. Do not run the old OpenTofu apply/bootstrap.
The HomeLab administrative MCP and its tunnel are unchanged.

## Research interface

The new `humboldt_etl.research_api:app` is separate from the historical
`humboldt_etl.api:app`. It connects only as `humboldt_research` to the
dedicated `humboldt` database on Compose service `db`. Supply the distinct
private `RESEARCH_DB_PASSWORD` to that service only. No fallback to the
database owner/ingestion environment, arbitrary SQL or write endpoints.
The initial fixed GET endpoints cover health/counts, meetings, agenda search
and ingestion-run summaries. Parcel lookup, raw payloads, diagnostic errors,
document metadata and object access are excluded. The role has only selected
column reads; transaction/statement/lock defaults are additional safeguards,
not hard resource ceilings or a substitute for grants.

Apply research-role.sql only to a newly initialized, isolated Humboldt
database as its bootstrap owner after reviewing role/schema ownership and
PUBLIC privileges. It removes PUBLIC connection/temp/create privileges in
that database and fails if the named reader already exists. It intentionally
creates a NOLOGIN role; enable LOGIN and set a unique password through an
owner-controlled private administrative session only after validation. No
password in source or chat. A separate ingestion login and reviewed DML
grants remain to be designed. Never attach the legacy shared .env to the new
research service. Do not publish the database or unauthenticated research API.

CI uses synthetic fixtures and the old image in a disposable runner only.
It checks the four routes and actual denied privileges using a separate
database login with the transaction read-only default disabled for denial
tests. No production data is needed. A passing CI job is not proof of a
secure production network, backup or end-to-end PCTX behavior.

## Remaining deployment gates

1. Inventory recoverable database archives and existing native S3 objects;
   validate scoped S3 access and read-back without overwriting them.
2. Replace the retired Debian/archived PostgreSQL image with a supported,
   tested PostGIS/pgvector build and immutable published image identities.
   Preserve PostgreSQL compatibility and verify migrations.
3. Review a native Compose definition with separate private bootstrap,
   ingestion and reader credentials, NVMe database/config storage and
   dedicated private networks; verify recovery and capacity. Keep old VM
   definitions inactive. Do not deploy this branch as-is.
4. Verify least-privilege identities, seed bounded authentic public records,
   idempotency, source provenance, freshness, backups and isolated recovery.
5. Add a separate research-only MCP endpoint and evaluate PCTX in isolation.
   Verify exact current release, transport compatibility, catalog and SDK
   execution, authentication, time/output/concurrency limits and denied
   access. PCTX must never receive the administrative MCP, Docker socket,
   raw database credentials or personal files. Treat records as untrusted
   data. Expose only fixed bounded reads and source links. A distinct
   connection/tunnel identity needs owner review.
6. Keep gaming host optional. ChatGPT supplies reasoning; PCTX batches
   deterministic queries. GPU workers are deferred until a benchmark
   demonstrates benefit. No local LLM service or autonomous power policy.

The current patch does not deploy PCTX, restore old data, build a supported
production image, provision ingestion credentials or change live systems.
