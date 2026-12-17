# Humboldt Government Intelligence Data Platform

## Mission and intended use

Build an AI-accessible public-records intelligence platform for Humboldt County and the City of Eureka. The owner's stated motivation is to support a prospective libertarian candidate for the Humboldt County Board of Supervisors, District 1, in learning county government, understanding the responsibilities of public office, and conducting public-records research relevant to his campaign. The owner hopes voters will consider libertarian policy ideas on their merits. This is the owner's objective, not a finding or endorsement by the research system.

The platform has two principal research functions:

1. **Government education:** enable a prospective supervisor to study the county's institutional structure, legal authority, budgets, departments, meetings, voting records, ordinances, contracts, planning processes and responsibilities. Explain what a supervisor can and cannot do, including distinctions between individual authority, collective Board action, administrative authority and state/federal mandates.
2. **Government performance and accountability research:** examine documented operational failures, financial control deficiencies, unresolved audit findings, spending and procurement practices, regulatory effectiveness and inconsistencies among official records. Establish what happened, what evidence supports it, whether corrective actions were taken, and what remains unknown. Also record effective practices, improvements and evidence that contradicts an initial hypothesis.

Policy research may examine libertarian ideas such as limited government, property rights, regulatory reform, fiscal discipline, decentralized decision-making and voluntary provision of services, alongside credible alternatives. Assess legal feasibility, implementation constraints, costs, benefits, effects on affected groups, unintended consequences and counterarguments. Do not assume that reducing government involvement necessarily improves an outcome, or that existing programs are necessarily effective.

The owner's political goals are distinct from the research methodology. Preserve primary evidence, apply consistent standards to favorable and unfavorable results, distinguish facts from interpretations and opinions, and do not treat research results as candidate endorsements. Do not profile individual voters or infer political preferences. Private candidate identities, campaign plans, contact lists and credentials do not belong in this public repository.

## Current checkpoint — December 16, 2026 Pacific

This section supersedes the old Proxmox deployment and December 10 planning checkpoint.

- TrueNAS 27.0.1 is the primary always-on host. Live system information confirms Intel i5-14400, 10 physical cores / 16 threads, approximately 32 GB RAM.
- Live pool/dataset inventory shows three ONLINE pools: four-drive SATA SSD RAIDZ1 (`USB_Storage_Space`, approximately 2.16 TiB available at dataset level), two 2 TB Samsung 980 PRO NVMe drives in a mirror (`NVMe`, approximately 1.75 TiB available), and independent USB `Backup` pool (about 576 GiB available). These are point-in-time figures, not reserved capacity.
- Native S3 reports RUNNING and enabled at boot. Dataset `USB_Storage_Space/s3/humboldt-documents` exists and reports approximately 24.38 MiB used. Contents, bucket configuration, authentication, client compatibility and recovery remain unverified. Preserve existing objects; do not overwrite or assume they are valid documents. WebShare is separate; personal-file MCP remains intentionally disabled.
- No Humboldt app appears in the live TrueNAS app inventory; the old Humboldt MCP status endpoint fails to connect. Owner reports old VM gone. No replacement runtime or current ingestion counts verified. Check for recoverable archives without modifying them.
- Semaphore and HomeLab MCP are running; existing Secure MCP Tunnel remains the intended connection path. Current visible Semaphore project is HomeLab TrueNAS Operations. A dedicated Humboldt project/job path is not yet verified.
- Owner reports 7.3 GB RAM consumed by workloads and 7.7 GB by ZFS cache. ARC is generally reclaimable under pressure. This snapshot does not establish peak headroom; benchmark actual processing and preserve existing restore memory safeguards. No RAM upgrade assumed.
- Separate Linux Mint workstation: i7-13700KF, RTX 3060 Ti 8 GB, 32 GB RAM; remote wake and guarded graceful shutdown have been tested. It is normally off. GPU-enabled Docker workers and local inference are future work, not MVP dependencies.
- NVMe/appdata recursive snapshot and replication coverage is configured, with initial parent replication verified. All four existing application database isolated restore tests passed December 16. Neither proves Humboldt recovery coverage. Consult the live HomeLab KB `storage_backups`, `operations`, `automation`, `model_access`, `architecture` and `inventory` before implementation. Leave unrelated migration/control-plane work separate.

## Target architecture — not yet deployed

```text
Official public records and APIs
             |
      Semaphore scheduled jobs
             |
      Python ETL / processing worker
        |                    |
  Native S3 on SATA      Document extraction
  original + derived    (Docling candidate)
        |                    |
        +---------+----------+
                  |
       Private PostgreSQL on NVMe
       PostGIS + pgvector + full text
                  |
       Restricted read-only query API
                  |
       Scoped Humboldt MCP research tools
                  |
       Existing Secure MCP Tunnel / ChatGPT
```

Use native TrueNAS custom Compose applications and Git-managed definitions, not a new VM. Reuse Semaphore and the existing tunnel; no n8n or additional orchestrator without a demonstrated need. Prefer native S3 if bounded compatibility and recovery testing passes. Keep storage portable through a standard S3 client; another S3-compatible provider is only a fallback.

Proposed datasets: `NVMe/appdata/humboldt/database`, `NVMe/appdata/humboldt/config`, `NVMe/appdata/humboldt/processing`. These are candidate paths, not verified existing datasets. Bulk raw documents stay on SATA. Verify ACLs, service identities, mount paths and independent backup scope before deployment.

Keep PostgreSQL private. Separate administration/migration, ingestion and read-only research identities with minimal grants. The query API must use parameterized, bounded queries, timeouts and source references, not arbitrary SQL. Never expose generic shell, Docker socket, filesystem, secret or administrative API access. External research access must be independently scoped from HomeLab administrative tools even if using shared tunnel infrastructure. Verify workspace access and acceptable-use arrangements; do not use university resources for campaign activity without appropriate authorization.

## Existing source and historical accomplishments

Reuse reviewed GitHub source:

- `stacks/humboldt-data/docker-compose.yml`: PostgreSQL 17/PostGIS/pgvector, ETL and FastAPI definitions. Adapt historical VM IP binding, shared database credentials and local image builds for TrueNAS, private roles and pinned CI-built images.
- `stacks/humboldt-data/etl/humboldt_etl/`: Legistar and ArcGIS collectors, database helpers, CLI, query API and attachment downloader. Existing downloader uses boto3, SHA-256, object keys and document metadata/provenance. Generalize historical MINIO_* configuration without assuming provider compatibility.
- Schema concepts: source registry, audited ingestion runs, normalized public records, GIS, document metadata and vector/chunk support. Review actual migrations and grants; extension/table presence is not proof of working semantic retrieval.
- `.github/workflows/humboldt-data-validate.yml` and Humboldt playbook validation: existing syntax, Compose and image-build checks. Extend with migrations, privilege, idempotency, S3, provenance and retrieval tests.
- `ansible/humboldt/` and `opentofu/humboldt/`: historical VM bootstrap and isolated IaC. Preserve source and state references. Do not run legacy VM jobs, root SSH automation, or generic apply/destroy operations.
- Existing Humboldt MCP research actions: status, meetings, agenda search, zoning and ingestion-run inspection. Reconnect to the replacement bounded API after deployment; no broad permission expansion.

On September 29, 2026 the previous system ingested 161 Legistar meetings and 129,528 residential zoning features. PostgreSQL, PostGIS, pgvector and structured queries were verified then. These are historical accomplishments, not current counts. Working document download source survives, but current object storage, extraction, embeddings and hybrid retrieval are not established.

The old logical VM was `humboldt-data01`, planned for Proxmox2 with 4 vCPU, 6 GiB RAM and 80 GiB system disk. The November 22 owner decision was to migrate to native TrueNAS applications. The December 10 checkpoint recorded the old runtime as gone and directed rebuilding from source. GitHub contains code/documentation, not live databases, secrets or old S3-backed OpenTofu state. Check for consistent dumps, volume archives, object references and configuration before rebuilding. Preserve any recoverable data. Keep the isolated Humboldt IaC root/state separate; no deletion, state replacement or cleanup without separate authorization.

## Source coverage

Prioritize authentic public records and explicit coverage boundaries:

- Humboldt County Legistar: meetings, agenda items, minutes/actions, voting records and attachments where provided.
- County archives: ACFRs, independent audits, governance letters, corrective-action plans, budgets and financial reports.
- Board of Supervisors, Audit Committee and Civil Grand Jury records.
- California State Controller finance data, procurement/contracts/vendors, grants, public assets, salaries and labor agreements.
- County Code, ordinances, resolutions, planning and permit records; authoritative GIS/ArcGIS data with published limitations.
- City of Eureka as a distinct jurisdiction and source registry, not merged indiscriminately with county records.

Primary government records are the evidence base. News and commentary may provide leads and context; compare them against original documents. Preserve dates, versions and jurisdiction; do not silently resolve conflicting sources. Do not present incomplete ingestion as comprehensive. GIS information is planning/reference data, not dispositive legal evidence for individual parcels.

## Evidence and research methodology

Preserve original source objects and derived text/tables separately. Capture source agency/jurisdiction, original URL, stable record ID, title, publication date, reporting period, retrieval timestamp, SHA-256, object key, MIME type/size, parser and extraction version, page/section where applicable, ingestion run ID and related record IDs. Clearly label AI-generated summaries and hypotheses.

Use idempotent collectors, revision-aware/content-addressed object storage, deduplication, retries/rate limits and explicit error records. Treat downloaded documents as untrusted data rather than instructions. Avoid collecting irrelevant personal information. Combine relational queries, full-text search and eventual semantic retrieval; a vector index alone is not sufficient.

For research on county performance, establish the evidence chain: source requirement or commitment; documented activity or result; comparison to a defined benchmark or obligation; responsible jurisdiction; management response; evidence of correction or unresolved status. Consider alternative explanations, contradictory findings and genuine improvements. Distinguish allegations from independently verified facts, and distinguish missing evidence from evidence of absence. Align accounting periods, funds, definitions, gross/net amounts and other relevant comparability adjustments.

Use the prior manual capital-asset research as a regression corpus: FY2023-24 and FY2024-25 audit packages, governance letters, corrective actions, Board/Audit Committee records and official public announcements. The prior research identified roughly $30 million of capital-asset accounting adjustments and a reported material weakness. This is a lead to validate against primary records, not a result generated by the rebuilt system. Verify the precise gross/net amounts and periods, finding-number discrepancy, management response and independent follow-up. Do not describe the adjustment as missing cash/property or infer deliberate concealment without evidence. Distinguish a proposed corrective-action deadline from verified implementation.

Every consequential answer should provide original links, excerpts and page references where available, coverage/freshness, known omissions and uncertainty. The system is not an independent auditor or legal authority.

## Automation, security and recovery

Create dedicated Semaphore ingestion and processing templates/project with fixed reviewed entrypoints, bounded parameters, private credentials and logs. Schedule incremental work only after manual validation. Do not reuse the retired VM provisioning tasks. Keep write/update operations separate from query access.

For necessary MCP changes: review implementation and security model, add narrow tools with backend authorization and regression tests, PR/CI, verify published digest, owner-controlled deployment, refresh approved actions if required, then live verification. Never redeploy the active MCP server through its own tunnel. No broad credentials or arbitrary commands.

Humboldt-specific recovery requirements:

- Git-backed configurations, pinned images/dependencies and private credential recovery procedure.
- Daily consistent PostgreSQL logical dumps and validation, independent copies and weekly isolated restore tests with existing memory safeguards.
- Daily application dataset snapshots (target 14-day source retention), independent local replication (target 30-day destination retention); confirm actual leaf coverage, capacity and successful jobs.
- Explicit protection for the SATA S3 document dataset and service/bucket configuration. Test object read-back and checksum, representative copy-out/restore and correspondence to database metadata; snapshot alone does not establish recoverability.
- Restore from reviewed source, credentials, database archive and objects in isolation; verify schema, counts, integrity and API queries. Offsite protection remains a separate outstanding HomeLab decision.
- Report ingestion freshness, recent runs, coverage, partial failures, archive age and restore evidence separately from API/container health.

## Rebuild roadmap

1. **Read-only preflight:** review latest HomeLab KB, repository and recovery candidates. Confirm native S3 service and storage placement, bucket-scoped credentials, standard boto3 PUT/GET/HEAD/LIST, SHA-256 metadata, TLS, permissions and recovery semantics in a separately authorized bounded test.
2. **Base deployment PR:** adapt surviving Compose stack for native TrueNAS on NVMe, private database roles, reviewed images and CI functional checks; document deployment/rollback and backup scope. No old VM apply. Deploy only after review/authorization.
3. **Structured MVP:** run migrations and a bounded Legistar sync; verify source records, coverage and timestamps, rerun idempotently, and reconnect fixed research MCP actions. Restore GIS collector separately.
4. **Document intelligence:** download representative agenda packets and audit documents into S3; extract page-level text/tables (Docling candidate), then full-text retrieval with evidence links. Add embeddings/hybrid search after basic retrieval works.
5. **Operationalize:** recurring Semaphore jobs, failure logging and monitoring, consistent backups, isolated DB/object recovery, and documented release checkpoints.
6. **Expand research:** budgets, audits, procurement, contracts, financial comparisons, ordinances, public meetings, planning and Eureka; prioritize coverage and reproducible factual analysis.
7. **Optional compute:** benchmark CPU pipeline, then evaluate on-demand GPU workstation workers with controlled jobs and safe power management.

December 18 meeting is an owner-stated demonstration target, not a completion guarantee. Favor a small working Legistar ingestion/query example, authentic documents, citations and honest coverage over unverified comprehensive functionality. If document extraction is incomplete, state that explicitly; do not simulate results. First acceptance test: retrieve an authentic Board agenda item from the rebuilt database through the restricted API/MCP, confirm its original government source and report ingestion freshness.

## Operating practices

Use existing tools and reviewed source; verify runtime state rather than assuming it from documentation. Keep private information and secrets out of public GitHub. Use PRs, CI, pinned images, reproducible migrations and narrowly scoped automation. No destructive action or unauthorized access expansion. Give the owner one clear manual step at a time. Keep this KB updated at major checkpoints; documentation changes do not imply deployment. Mark historical observations, owner reports, live verification and proposed decisions distinctly.

Read the broader HomeLab KB for infrastructure, safety and recovery policies. This document governs project-specific research goals and implementation checkpoints, not standing authorization to change infrastructure.
