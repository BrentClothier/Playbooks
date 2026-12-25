# Native TrueNAS RomM migration

Pins the source RomM and MariaDB image manifests. Avoid an engine conversion and version upgrade during migration. Use local host paths, no database port publication, port 30080 on the approved private IPv4 address. Preserve original library/assets/config mount destinations.

The fixed create profile reads the immutable Compose commit and verifies the Git blob. It is disabled unless TRUENAS_ROMM_DEPLOY_ENABLED=true, uses the existing private TRUENAS_CATALOG_BIND_ADDRESS, requires preflight and exact confirmation, and records a persistent create-attempt fence. Never retry an ambiguous create; inspect job and runtime state. Never self-redeploy the active MCP tunnel.

## Owner preparation
- Stop old containers and shut down the source VM so it cannot restart writers. Inspect anonymous /romm volume for additional persistent data. Do not overlay the entire application directory with a stale copy.
- Verify repaired database, independent physical archive, tested logical dump, matching recursive pre-install snapshots and preserved ownership. Compare original DB credentials to the restored accounts.
- Create root-owned mode 0700 private directory in the RomM appdata parent and root-owned mode 0600 romm.env and database.env files. Use Compose env_file format raw, one KEY=value per line with no line breaks in values, no shell sourcing. Recover only original app/database settings from the private container inspection archive; no credentials in Git, MCP environment or tool arguments. Required app keys DB_NAME, DB_USER, DB_PASSWD, ROMM_AUTH_SECRET_KEY; required database keys MARIADB_ROOT_PASSWORD, MARIADB_DATABASE, MARIADB_USER, MARIADB_PASSWORD. DB_HOST is fixed in Compose. Preserve other explicitly configured metadata provider and OIDC settings. Confirm Compose supports raw env_file format and validates the rendered definition without printing configuration. Confirm port free and actual access permissions; preflight checks metadata only.
- Verify actual runtime mounts, image manifests, login, game count, saves, assets and representative playback/download; protect appdata through recursive snapshots and independent replication. Add consistent scheduled database dumps with restore tests. Retain stopped source and independent recovery copies.

### Existing deployment image policy
The original pinned migration recipe remains a historical fixed-profile contract. For the existing deployment only, docker-compose.rolling-images.yml records the owner-selected image references as of Dec 16, 2026. Do not deploy the historical recipe or overlay blindly: preserve the actual private Compose configuration, mounts and credentials and review each candidate manifest/version before an update. Use the existing TrueNAS dashboard for reviewed updates, not automatic pulls.

### Owner recovery diagnostic (candidate)

Post-cutover December 24: the fixed current appdata root is
`/mnt/NVMe/appdata/romm` and its replica is
`/mnt/Backup/NVMe-appdata/romm`. Database, resources, Redis and both
private raw env files use NVMe; legacy library/assets/config and the
legacy file-copy cron remain on SATA with the existing Backup/applications
destination. Retained SATA appdata is not accepted as current recovery
evidence. Capture a fresh post-cutover private bundle before using the
revised smoke runner; the prior SATA bundle and matching old helper
revisions remain historical recovery evidence and must be preserved.
The new runner pins the new diagnostic bytes and the unchanged database
restore verifier. Existing image pins and isolation/memory guards remain
unchanged. No production redeploy or MCP action refresh is needed.

Run the reviewed, hash-verified scripts/truenas/romm_recovery_diagnostic.py
as root with Python isolated mode and no arguments, on the NAS console.
No MCP image rebuild or permission change. The fixed script only inspects
the exact running RomM service, expected mounts and generated local /romm
volume, compares the legacy source to Backup/applications/apps/romm using
a bounded rsync metadata dry-run (no delete or checksum pass), checks the
historically reviewed root cron 1 command and recent homelab-backup journal
markers, and compares the two bounded protected env files on appdata and
its replica privately. It never runs the cron or enters containers. The
JSON output includes counts and booleans, not filenames, volume IDs, raw
commands, hashes of secrets, credentials or configuration contents. Reads
can update access times; there are no intentional application or backup
writes. No new schedule or automated execution.

A null result is unavailable (including an unexpected mount, volume layout,
changed inventory, timeout or output bound). Exact command mismatch must
be reviewed owner-side without printing or running the stored command; do
not loosen the check simply to obtain a pass. Journal success is a logged
marker, not exclusive proof of scheduled execution. A clean rsync dry-run
does not compare file contents or extra backup files. The script counts
entries in the backing volume under shadowed bind targets separately from
unshadowed entries; neither is automatically disposable. Confirm which
unshadowed contents are application-managed or reproducible before planning
any copy or mount replacement. Current env byte equality does not establish
private Compose or effective runtime recovery. A complete isolated app
recovery remains unverified. No upgrade, migration, deletion or cleanup is
authorized by this diagnostic.

### Owner private configuration recovery capture (candidate)

After the read-only diagnostic verifies both env files match their replica,
run the reviewed hash-verified diagnostic with the explicit argument
`capture-config` as root (Python isolated mode). With no arguments it is
still the read-only inventory. The new operation captures the actual native
custom app's structured private Compose via the fixed local app.query call,
checks the two expected running services and actual image config IDs,
retained repository digests, fixed runtime mounts, protected source/replica
env files, and configured raw env values including explicit environment
overrides against the effective running container environments. No shell
sourcing, no compose execution, no pulls or container lifecycle actions.
Unexpected raw format, dependency, image or environment differences block;
inspect locally without dumping secrets. Rechecks the inputs before writing.

Writes a new uniquely named mode 0700 directory on mounted independent
Backup/system/romm-config-recovery, with mode 0600 original structured
Compose JSON, image-pin-only candidate JSON, two env files, runtime image
identity JSON and final private manifest. Reads back and checks every file;
manifest written last. No overwrite, deletion or automatic expiry, and
incomplete bundles without a valid manifest are not success. All these files,
including manifest hashes, are private; do not share or commit them. Output
is limited to bundle identifier, public image references and boolean outcomes.
Keep the prior images and original source. Backup is a local single drive,
not offsite, and the bundle does not contain image layers or application data.
A saved candidate is not a validated Compose deployment or isolated app
restore; separately review external dependencies (including Authentik),
matching database archive, recovery copy of legacy data and isolated
network/storage before any actual restore.

### Isolated application smoke test (candidate)

Owner capture succeeded Dec 21 18:52 Pacific. The next stage is an explicit
root-only `romm_app_restore_smoke.py smoke-test <exact-bundle-id>` invocation.
Stage all three reviewed Python files (this runner, romm_recovery_diagnostic.py
and database_restore_verify.py) in a fresh root-private temporary directory,
verify their exact Git blob hashes and run with Python isolated mode. The
runner also checks the two helper hashes and the installed database restore
verifier inode/hash, takes its exclusive lock, refuses existing test
containers, and enforces the existing 4 GiB MemAvailable guard. Do not lower
the guard or tune ARC to force admission. Do not retry automatically.

The runner checks the private bundle manifest and original/pinned Compose
relationship; uses only the reviewed exact cached Linux/amd64 app and DB
images by ID, no pulls. It imports the recent bounded logical dump into
scratch MariaDB, reads restored table counts using the recovered application
DB login, and starts RomM with only recovered DB credentials/signing key
and explicit local overrides. DB network none, app shares only that scratch
loopback namespace; no external network, published ports, production
binds, volumes from other containers, privileged mode, device access or
production Compose deployment. OIDC is disabled and external provider
credentials omitted. Test scratch storage is bounded tmpfs (app writable
image layer has no separate disk quota); combined container memory limits
3 GiB, no swap beyond limit, per-container CPU/PID caps and bounded
subprocess/readiness steps. Verify exact scratch identity and limits before
start and after start. Require loopback-only network interfaces, HTTP 200
JSON from /api/heartbeat, and a subsequent DB login. Cleanup only containers
created by the invocation after identity/label checks; verify cleanup and
unchanged archive. No output of private files, env values, raw logs or
response bodies. If cleanup cannot be verified, inspect locally before
another test; never prune production volumes or unrelated containers.

This first stage deliberately uses empty scratch library, assets, config,
resources and Redis, not recovered file data. A pass establishes an
isolated app boot against restored DB and recovered DB login, NOT full
Compose recovery, authentication/login, OIDC recovery, media/save recovery
or offsite coverage. A blocked or failed result is not proof of production
corruption. Further independent file recovery and controlled functional
testing require separate review. No upgrade or migration authority.
