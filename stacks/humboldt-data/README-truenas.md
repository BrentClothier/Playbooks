# Humboldt native TrueNAS base application

This is a proposed fresh deployment of the public-records database and
restricted structured research API. It does not deploy anything by itself. The old VM
Compose, Ansible and OpenTofu definitions remain historical recovery
references; do not run them against the replacement.

For the owner-installed private Compose preparation and guarded Legistar
job, see [the native runner runbook](../../scripts/humboldt/README-native-jobs.md).
The runbook supersedes manual password/template preparation for that path.

## Release and deployment gates

1. Review the PR and its native smoke test. The test uses synthetic records
   in a disposable GitHub-hosted PostgreSQL instance, not live county data.
2. After merge, verify successful main-branch publication and record the
   two exact GHCR digest references in the workflow summary. Do not use
   mutable tags for the installed application. The workflow resolves the
   upstream build images to digests and validates the exact images it
   publishes; apt and Python transitive packages are not yet fully locked.
   Registry visibility/pull authorization must be checked independently.
3. Inspect any recoverable Humboldt dumps, prior objects and configuration
   before creating a fresh database. Preserve old data and state. If old
   PostgreSQL data survives, use a separately tested logical dump/restore
   into the new image, not an in-place mount of an old cluster. The new
   PostgreSQL 17/PostGIS 3.7 image uses a newer Debian base; this is not a
   physical-volume upgrade.
4. Confirm the dedicated NVMe dataset, capacity, ownership and independent
   replication coverage, and create an empty database leaf only after
   explicit authorization. Proposed path:
   /mnt/NVMe/appdata/humboldt/database. No automatic host-path creation.
5. Privately generate three distinct strong passwords. Set the variables
   below using the reviewed Compose template. Resolve the template to a
   private YAML file before importing it as a TrueNAS custom app if the UI
   does not supply Compose interpolation variables. Review the resolved
   services, paths, ports and image digests locally. Never paste the
   resolved secret-bearing file into GitHub, chat, job logs or the KB.
6. Import only docker-compose.truenas.yml, with the application name
   humboldt. Verify database and API health, the exact data mount, and no
   database port publication. The API is initially bound to host loopback.
   A healthy empty database is not evidence of ingestion.
7. Establish the project's logical backup, independent replica and
   isolated restore procedure before treating the database as durable.
   Keep credentials and configuration recovery material separately.

## Private variables for the base template

| Variable | Requirement |
|---|---|
| HUMBOLDT_DB_IMAGE | Reviewed ghcr.io/brentclothier/humboldt-native-db@sha256:... |
| HUMBOLDT_APP_IMAGE | Reviewed ghcr.io/brentclothier/humboldt-native-app@sha256:... |
| HUMBOLDT_DB_PATH | Reviewed, dedicated empty NVMe dataset path |
| HUMBOLDT_ADMIN_PASSWORD | Unique private bootstrap/maintenance password |
| HUMBOLDT_INGEST_PASSWORD | Unique private ETL password |
| HUMBOLDT_READER_PASSWORD | Unique private query password |
| HUMBOLDT_API_PORT | Unused loopback port, default 8780 |

The database initialization script is embedded in the image and runs only
for a new cluster. It creates non-superuser ingestion and reader logins
after the existing schemas. The reader is `humboldt_research`, created from the same column-level
policy tested in PR #122. The API receives only `RESEARCH_DB_PASSWORD`
(mapped from the private `HUMBOLDT_READER_PASSWORD`). The original broad
reader role and legacy API are not used in this fresh deployment. Parcel
queries, raw records, diagnostic errors and document contents are excluded.
Read-only transaction defaults and timeouts supplement actual grants. The ingestion
login has schema-scoped DML and sequence privileges, not database/schema
creation, role administration or TRUNCATE. New migrations require explicit
review of grants; no automatic privilege expansion. The API never receives
the bootstrap or ingestion password. Changing Compose passwords later does
not rotate existing database roles; use a separate reviewed rotation
procedure. If initialization fails, preserve diagnostics and inspect the
cluster rather than deleting or restarting it blindly.

## Deliberate boundaries

- The initial API is loopback-only, not an authenticated remotely exposed
  service. Do not change it to an all-interface or public bind. A subsequent
  reviewed PR must establish a private, authenticated MCP-to-API route
  compatible with TrueNAS networking, including negative access tests.
  Existing MCP tools remain disconnected until that route is verified.
- docker-compose.truenas.jobs.yml is a separate Compose overlay for
  one-shot ETL jobs. Do not import it with the base app or enable periodic
  jobs yet. A reviewed runner must verify the actual native application
  network/project, image digest, job entrypoint and credentials before
  connecting; no arbitrary Docker socket or host shell access via MCP.
  The fixed owner-installed runner in the linked runbook implements a separate
  restricted Legistar path, without importing this overlay.
- HUMBOLDT_S3_ENDPOINT, HUMBOLDT_S3_ACCESS_KEY, HUMBOLDT_S3_SECRET_KEY and
  HUMBOLDT_S3_BUCKET are provider-neutral job variables mapped to the
  existing boto3 collector's historical MINIO_* names. The bucket default
  is humboldt-documents. Native TrueNAS S3 compatibility, TLS, existing
  contents, bucket permissions and recovery remain unverified. Do not
  start document capture before the bounded S3 compatibility preflight.
- No Docling, embeddings, new ingestion sources, external-user permissions,
  MCP changes, or automatic TrueNAS deployment are included in this stage.

## CI and acceptance

.github/workflows/humboldt-native-truenas.yml builds the native database
and existing ETL/API image, starts a temporary stack, verifies extensions,
actual non-admin credentials and role restrictions, seeds synthetic
records, checks the restricted HTTP endpoints, real-login SQL denials and port bindings.
The separate publish job only runs on main pushes after validation and
rebuilds and tests the precise local images before pushing them to GHCR.
The reported digests must be verified before deployment. CI fixture
records never belong in the real database.

The first production acceptance test after a subsequent authorized
ingestion run is to retrieve an authentic Legistar agenda item with its
original source URL and an audited ingestion timestamp. Report actual
coverage and gaps. Test database and document backup/restoration separately.
