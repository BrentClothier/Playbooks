# Humboldt Government Intelligence Data Platform

## Goal

Build a factual public-records research platform for Humboldt County government data.

The infrastructure is designed as:

```text
Public government sources
        |
Semaphore scheduled ETL
        |
PostgreSQL + PostGIS + pgvector
        |
read-only retrieval/MCP
        |
ChatGPT
```

The system should preserve provenance and make cross-source inconsistencies discoverable.

## Planned VM

Logical name: `humboldt-data01`

Planned placement:

- Proxmox node: `proxmox2`
- clone source: `ubuntu-2504-cloud-uefi-prep`
- storage: `USB_Storage_Space`
- 4 vCPU
- 6 GiB RAM
- 80 GiB system disk

Exact network addressing is deliberately omitted from this public documentation.

## IaC isolation

The project has a dedicated OpenTofu root:

`opentofu/humboldt/`

It uses separate state and must not be applied through the generic root OpenTofu configuration.

## Data services

The Compose stack under `stacks/humboldt-data/` now runs:

- PostgreSQL;
- PostGIS;
- pgvector;
- ETL worker image;
- a narrow read-only HTTP query API for structured public records.

The database itself is not published to the LAN. The query API exposes fixed,
parameterized read endpoints rather than arbitrary SQL.

Current schema concepts include:

- source registry;
- ingest-run auditing;
- document metadata;
- semantic chunks/vector search;
- provenance fields.

## First implemented sources

The initial structured ingestion set is:

- Humboldt County Legistar meetings, agenda items, minutes/action text, and
  attachment metadata;
- Humboldt County ArcGIS Residential Zoning polygons.

The County's official Board page points users to Humboldt Legistar for meeting
materials. County GIS data is planning/reference data and must not be treated
as legally authoritative for parcel-specific decisions.

## Intended sources

Additional examples include:

- Board of Supervisors / agenda systems;
- county GIS/ArcGIS;
- budgets, ACFRs, audits, and financial reports;
- California Controller data;
- Grand Jury reports;
- procurement/contracts/vendors;
- salary and labor-agreement data;
- planning/zoning;
- permits;
- grants/assets;
- County Code.

## Provenance requirement

Ingested records should retain enough metadata to answer where a fact came from, including where applicable:

- source URL/document identifier;
- agency;
- reporting period;
- retrieval timestamp;
- raw-object location;
- parser/version;
- ingestion job identifier.

## Automation

A dedicated Semaphore project is planned: `Humboldt Government Intelligence`.

Scoped templates will handle isolated OpenTofu provisioning and bootstrap automation. Generic HomeLab root apply templates must not be used for this project.

## Current status

The isolated VM has been provisioned and bootstrapped. PostgreSQL, PostGIS, and
pgvector have been verified. The read-only query API is healthy.

The first successful structured-data sync completed on 2026-09-29 and ingested
161 Legistar meetings plus 129,528 residential-zoning features. Ingestion runs
are audited in PostgreSQL so later refreshes can be checked for success/failure.

The first ingestion/query implementation provides:

- repeatable Semaphore-driven public-data sync;
- audit records for each ingestion run;
- normalized Legistar meeting and agenda-item tables;
- PostGIS-backed residential zoning features;
- narrow read-only query endpoints;
- HomeLab MCP tools for status, meeting lookup, agenda search, zoning lookup,
  and ingest-run inspection.

Service availability and ingestion freshness are separate checks. A healthy API
does not prove that collectors completed recently; inspect the relevant source
timestamps and audited ingestion runs before describing the dataset as current.

Capacity planning must use representative workload tests. Structured API
collection is often limited by network and database throughput, while OCR,
embedding generation, and local inference can have materially different CPU,
memory, accelerator, and storage-I/O requirements. Do not size future hardware
from collector status alone.

## TrueNAS app migration decision (owner intent, November 22, 2026)

The `humboldt-data01` guest is not inherently needed long-term. The deployed
PostgreSQL/PostGIS/pgvector database, read-only API and ETL worker are already
defined under `stacks/humboldt-data/docker-compose.yml`; these can be adapted
to TrueNAS-managed custom Compose and persistent datasets. Keep PostgreSQL
private. The VM was observed stopped and the API unreachable during the
pre-migration review, but that **does not** prove its data is expendable.

Before removing the VM or repurposing its ZFS storage, preserve a consistent
PostgreSQL dump and the local Docker database volume, application configuration
and any object-storage references. Verify data counts, provenance, API
endpoints and ETL results after restoration on TrueNAS. GitHub contains the
playbooks, Compose source and OpenTofu definitions, **not** the live database,
secrets, or the S3-backed OpenTofu state. Review the existing isolated MinIO
state backend before any destroy/recreate operation.

The existing Ansible playbooks and Compose networking refer directly to the
old guest endpoint and provisioning mechanism. Adapt service addresses,
publish bindings, source data locations and the HomeLab MCP Humboldt API URL
before cutover; do not assume a Docker Compose launch alone completes migration.
Use a fresh Semaphore environment for any retained scheduled ETL rather than
the old VM-provisioning tasks, and remove legacy OpenTofu destroy/apply actions
only after resources/state and dependencies have been reconciled.

## Next steps

1. validate the first live Legistar and ArcGIS ingestion runs;
2. schedule recurring public-data syncs in Semaphore;
3. add MinIO raw-document storage;
4. ingest agenda/document attachments and extract text;
5. add embedding generation and semantic retrieval;
6. expand to budgets, audits, contracts, finance, planning, and permits.

## December 10, 2026: rebuild checkpoint (supersedes legacy VM plan)

Owner reports old Humboldt runtime gone; no live replacement verified. Rebuild from reviewed stacks/humboldt-data Git source, native TrueNAS custom app and persistent datasets, private PostgreSQL/PostGIS/pgvector. Historical counts and schemas are not live data. Preserve any recoverable archive and reconcile isolated legacy IaC/state; no generic destroy. Owner wants a working demo for the December 18 meeting. Prioritize Legistar ingestion and provenance, raw public documents in dedicated S3 object storage, extraction (Docling candidate), then embedding and fixed query API/MCP; schedule ETL in Semaphore and establish independent DB/data backups. Native S3 service not yet enabled or configured; verify TrueNAS 27 supported licensing/API/bucket and recovery semantics before implementation. Keep S3 credentials private and distinct from personal WebShare; native personal-file MCP remains disabled. Consider NVMe for database and SATA for bulk raw docs after recovery/capacity checks. Proposed design is not a deployed system; verify ingestion, counts, provenance and API results for the demo.
