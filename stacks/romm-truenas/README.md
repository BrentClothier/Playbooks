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
