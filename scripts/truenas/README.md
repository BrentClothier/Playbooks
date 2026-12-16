# Approved TrueNAS backup operations (Stage 4)
 
This host-side helper is intentionally separate from the MCP container. It does not open a shell endpoint, run remote input, modify the current cron backup, delete destination files, or overwrite source files. It supports two fixed operations: checksum dry-run of selected legacy file data, and an isolated bounded sample content restoration. Neither establishes full media/DB/ACL recovery.

Install the reviewed script on a persistent private TrueNAS dataset, root-owned with protected ancestor directories. Keep the private JSON config root-owned mode 0600 in a protected directory, not in Git or a shared writable dataset. Fields:

- source_mount: exact mounted legacy source dataset, whose data/ directory contains the selected groups.
- backup_files_mount: mounted files dataset on the independent Backup pool.
- backup_applications_mount: mounted applications dataset on the same Backup pool.
- sample_group: files or applications.
- sample_relative_path: one existing nonempty regular file <=64 MiB inside the selected group's fixed directory set. Choose a representative nonsecret file; no symlinks.

Both operations validate mountpoints and pool layout first. Verify reads all selected data and can take time; do not run on every health poll. Schedule it separately from the nightly rsync, or operate against consistent snapshots after adapting the workflow. A mismatch may mean legitimate changes since the last nightly backup, not corruption. Restore copies one backup sample to a newly created private temporary directory and compares its SHA-256 and size to the restored copy; it also checks the current source when available. It does not preserve ACLs or test databases.

Use a fixed local invocation or a separately approved Semaphore task that invokes the reviewed, installed script and private config path with one fixed operation. Do not expose a generic host shell, runtime arguments, arbitrary file paths, or a root-capable SSH proxy through MCP. Configure and verify the exact task template and dedicated execution identity before permitting execution through the existing Semaphore action. If elevated privileges are necessary for access, grant only the exact reviewed fixed invocation; never authorize a generic Python or shell interpreter. Prefer read-only ACLs on selected data when feasible. Do not enable a broad TrueNAS SYSTEM_CRON_WRITE role just to run these helpers.

This repository change does not install a script, create a task, or prove actual backup results. The current nightly cron stays unchanged. Check the GitHub tests and run a controlled live restore before claiming protection.


## Database archive retention (read-only preview)

Run the reviewed owner-installed helper as root using isolated Python:
`/usr/bin/python3 -I /mnt/Backup/system/database_retention_preview.py preview`.
It reads only metadata of exact timestamped production archives in the four
fixed private directories under the mounted Backup/system dataset, using
existing per-app shared locks; it never creates a lock, reads archive contents,
executes a database command, removes files or accepts arbitrary paths. Unknown
filenames remain untouched. Unsafe metadata, a busy/missing lock, unavailable
mount, or oversized inventory fails closed. Output contains per-app counts and
logical bytes only, with failures on stderr and a nonzero exit status.

Candidate policy for owner review: keep every archive for 90 elapsed days,
the newest point per UTC month over the current and preceding eleven calendar
months, and the newest point on each of the latest 30 distinct UTC days even
if older. With fewer than 30 distinct days or no archive within 36 hours, retain
everything. Archive freshness and filenames do not establish restore integrity.
No actual pruning implementation is included. Before any deletion-capable
follow-up, verify isolated restores, identify and preserve designated known-good
recovery points, verify independent backup coverage, review the live preview
and obtain specific owner authorization. Logical candidate bytes are not
reclaimable space, particularly with ZFS snapshots. Do not modify snapshot
retention or expose archive contents through MCP.


## Latest logical archive isolated restore verification

Install the reviewed database_restore_verify.py as a root-owned private
file at /mnt/Backup/system/database_restore_verify.py. Run one app at a
time as root with isolated Python, for example:

```sh
/usr/bin/python3 -I /mnt/Backup/system/database_restore_verify.py restore-test semaphore
```

Allowed application names: semaphore, romm, authentik, mealie. The newest
matching private archive must be fresh within 36 hours and at most 512 MiB.
The existing backup lock is held shared during the test. The helper never
reads production container configuration, binds production paths, publishes
ports, pulls images, or uses production credentials. Fixed reviewed local
database image references are resolved to cached image IDs; the Semaphore PostgreSQL 16.16, MariaDB 13.0.2 and PostgreSQL
18.7 references are digest-qualified. Re-review the profiles when versions
change. Scratch containers have no network, read-only root filesystems,
temporary RAM-backed database storage, a 3 GiB memory cap, one CPU and
bounded process counts. The helper requires 4 GiB available host memory and
serializes invocations of the installed script. No routine cron yet.
PostgreSQL restores stop on error and skip original ownership and grants.
MariaDB imports the reviewed SQL archive without forcing past errors and
disables its event scheduler at startup. The helper counts rows of restored
tables and compares the archive SHA-256 before and after (not against an
independent known-good digest). It removes only its own verified scratch
container on normal completion or handled failure. Forced interruption or
Docker failure may leave a scratch container: inspect its unique label and
identity before owner-approved cleanup, never use generic pruning.

Output is sanitized counts, archive timestamp/bytes and pass/fail stage.
Passing demonstrates a logical import and readable populated database, not
application startup, original grants, semantic equality to live data, or
whole-host disaster recovery. Unit tests cover selection, isolation guards,
and failure handling; real image entrypoint compatibility and production
archive restore success require live owner-run tests. Do not authorize
pruning or migration from CI success alone.


## Weekly restore verification runner

After all four isolated manual restores pass, install reviewed
database_restore_weekly.py beside the exact reviewed restore verifier in
/mnt/Backup/system. Run as root using isolated Python:

```sh
/usr/bin/python3 -I /mnt/Backup/system/database_restore_weekly.py weekly
```

The wrapper checks the installed verifier's reviewed Git blob identity,
serializes weekly runs, keeps the existing 4 GiB memory safeguard, and
retries only memory preflight blocks, after 60 and 180 seconds. It checks for
leftover labeled scratch containers before and after tests, blocks further
restore attempts if one remains, and never automatically removes an
unknown container. It continues independent app checks after ordinary
failures. Only reviewed sanitized result fields are persisted atomically
in private database-restore-evidence/{app}-latest.json and
{app}-last-success.json. A failed attempt does not overwrite last-success.
These are separate files, not a single transactional record; a crash may
leave latest and last-success from different attempts. No archive deletion,
production modification, or independent recovery proof is implied.
The runner uses the verifier's internal timeouts rather than killing its
parent mid-cleanup. Review the pinned helper identity when updating it.

After a successful manual wrapper test, owner may configure one native
TrueNAS cron job for Sunday 07:00 local, root, command as above, hide
successful stdout and expose failure stderr. Verify actual schedule,
time zone, no duplicate, first scheduled execution, email delivery and
evidence independently. Health Watch can verify schedule metadata now;
it cannot yet read these fixed evidence files or prove weekly execution.
A follow-up bounded read-only evidence action is required before claiming
that coverage. No generic file reads or new write grant.


## Planned native image-update workflow

The owner wants TrueNAS dashboard notifications for custom applications and
explicit review before applying updates. This is a staged policy change, not
an authorization for unattended updates. Native catalog applications remain
catalog-managed; MCP and the tunnel retain immutable image references.

First install and run the reviewed RomM and Semaphore logical backup helpers
on the existing deployment, preserving private rollback copies and cron
configuration. The helpers accept the official MariaDB 13.0 release series
and PostgreSQL 16 trixie series, including existing exact references. They
check the actual local database version, client version, exact Compose
project/service, bind mount and full running container ID before publishing.
No arbitrary engines or major upgrades. These checks are not restore tests.

Candidate rolling references for a later, separately reviewed production
cutover: rommapp/romm:latest, semaphoreui/semaphore:latest,
postgres:16-trixie, and mariadb:13.0 (verify the latter exists and is supported
before selecting it). Do not use latest for a database. Changing a tag can
pull a new image immediately; inspect the exact remote manifest and release
notes before editing, preserve the actual prior digest and private Compose
configuration, verify fresh logical and independent storage backups and
restore compatibility, and change one application at a time. Do not presume
a tag change is a notification-only change or that reverting an image
reverses database migrations. Review every affected maintenance, restore,
and deployment profile before cutover; fixed historical migration and
restore references remain unchanged in this preparation PR.

The read-only truenas_image_updates action reports bounded local image
update flags from app.image.query. It can include unused images and does not
identify future release versions or guarantee that a digest-pinned image
has no newer release. Compare running references and upstream release
information. No new credentials or write action are introduced. Verify
the published MCP image, owner deployment, action refresh and live API
response separately. Never self-redeploy the active MCP tunnel.

### December 16 transition and restore profiles
Owner completed the four rolling-tag changes after fresh backups, stopped DB snapshots and version/manifest inspection; both post-change DB backup helpers passed, RomM catalog API responded, and Semaphore credential-free runner passed. The revised restore verifier selects the reviewed Dec 16 PostgreSQL 16.16 and MariaDB 13.0.2 manifest digests and exact Linux amd64 configuration IDs, rather than resolving mutable production tags. Verify cached digest and actual production IDs before installing; missing or different image fails closed. Preserve rollback images. Update the weekly wrapper's HELPER_BLOB together with the verifier, install both only after CI, retain root/private modes and old copies, verify fresh isolated restore evidence. No automatic image pulls or relaxation of the memory safeguard. Historical migration/creation recipes are unchanged; see image-only rolling overlays for the declared current image policy. New restores remain unverified.
