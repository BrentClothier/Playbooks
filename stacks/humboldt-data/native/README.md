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

The native TrueNAS database image now copies this exact policy and applies
it through its fresh-cluster bootstrap. For manual testing, apply
research-role.sql only to a newly initialized, isolated Humboldt database
as its bootstrap owner after reviewing role/schema ownership and PUBLIC
privileges. It removes PUBLIC connection/temp/create privileges in
that database and fails if the named reader already exists. It intentionally
creates a NOLOGIN role; the native bootstrap enables LOGIN with the
separately generated private reader password. No password in source or chat.
The existing native bootstrap separately provisions the non-admin ingestion
login. Never attach the legacy shared .env to the new research service. Do not publish the database or unauthenticated research API.

Both the historical and native CI suites use synthetic fixtures in disposable
runners. Only the native workflow builds production candidates. Both suites
check the four routes and actual denied privileges using a separate
database login with the transaction read-only default disabled for denial
tests. No production data is needed. A passing CI job is not proof of a
secure production network, backup or end-to-end PCTX behavior.

## Remaining deployment gates

1. Inventory recoverable database archives and existing native S3 objects;
   validate scoped S3 access and read-back without overwriting them.
2. Reuse the existing native PostgreSQL 17/PostGIS 3.7/pgvector build.
   Verify updated native CI, published immutable digests, registry access,
   supported base and migration compatibility before deployment.
3. Review the integrated native Compose definition and owner preparation
   helper with separate credentials and NVMe database/config datasets.
   Verify recovery and capacity. Keep old VM definitions inactive.
   See ../README-truenas.md and the native runner runbook.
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

The integrated source does not deploy PCTX, restore old data, provision
live credentials or change live systems. The native build/test/publish
workflow and deployment gates remain distinct.
