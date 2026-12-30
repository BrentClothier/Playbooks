# TrueNAS Stage 3 administration (proposed)

Target TrueNAS 25.10 API. The first increment adds catalog inventory, creation of one explicitly permitted filesystem dataset, a nonrecursive snapshot of an explicitly permitted dataset, and start/stop of an explicitly permitted non-management application. It does not install apps, execute arbitrary Compose, delete, rollback, restart, change permissions, create snapshot schedules or execute shell commands.

## Deployment gate

Merge only after CI and review. Deploy the published image manually outside the active tunnel. Retain the old image/config and independent management access. Refresh ChatGPT Action control, approve only intended actions and verify read-only calls first. Do not turn on writes merely to test reads.

## Configuration

Defaults are fail-closed. Set TRUENAS_ADMIN_ENABLED=true only after reviewing the following private environment values. The admin key must differ from the diagnostic key. Prefer a distinct least-privilege account with the version-appropriate dataset/snapshot/app write roles and job visibility; do not assume a dedicated key alone restricts account permissions.

- TRUENAS_ADMIN_USERNAME and TRUENAS_ADMIN_API_KEY: private dedicated credentials; never commit them.
- TRUENAS_ADMIN_DATASETS: comma-separated exact names for dataset creation (no wildcards). Each parent must exist and be a standard filesystem. No auto-created ancestors.
- TRUENAS_ADMIN_SNAPSHOT_DATASETS: comma-separated exact existing dataset names.
- TRUENAS_ADMIN_APPS: comma-separated exact non-management app names, vetted by the owner. Do not allow dependencies of the MCP connection, tunnel or remote administration. Built-in protections block common management names; they do not discover dependency graphs.

The confirmation string is a target-binding input check, not an independent human consent or authorization mechanism. The user must authorize consequential writes in the current task; the backend checks its configured target scope. No generic RPC tool accepts user-supplied method/parameter objects.

## Validation

First create a deliberately approved empty application dataset, inspect its root stat, create a nonrecursive snapshot, and requery inventory. Test application lifecycle on an approved noncritical app only, not Tailscale or the management plane. Job success plus reported app state is not a functional endpoint check. A pending or unknown job outcome requires inspection before retrying. Never automatically clean up or roll back on failure. Keep write credentials disabled until CI and deployment are verified.

Documentation for the 25.10 API: https://api.truenas.com/v25.10/ (pool.dataset.create, pool.snapshot.create, app.available, app.start, app.stop). The exact deployed patch release still requires live validation.

## Git-backed Semaphore bootstrap

The first deployment action is deliberately create-only and fixed to Semaphore,
the reviewed Playbooks merge commit f6bb37ba1eda27d2fa700bfabcd4ddc52e61f32a,
and the approved Compose blob ed1c7643432311c32f0ae34abe9002f722f23df2.
The server downloads the exact file over verified HTTPS, rejects redirects and
unexpected content, and accepts no caller-supplied YAML, URL, Git ref or app name.
Future approved versions require a separately reviewed code change.

Set these private MCP environment variables only if the owner approves initial
deployment:
- TRUENAS_SEMAPHORE_DEPLOY_ENABLED=true
- TRUENAS_SEMAPHORE_DB_SECRET: unique random 32–128 URL-safe characters.
- TRUENAS_SEMAPHORE_ADMIN_SECRET: a different random 32–128 URL-safe characters.
- TRUENAS_SEMAPHORE_ENCRYPTION_SECRET: standard base64 encoding of 32 random bytes.
- TRUENAS_SEMAPHORE_BIND_ADDRESS: exact private IPv4 assigned to the TrueNAS host.

The existing separate admin credential must be enabled. Keep credentials out of
Git, chat and logs. The rendered Compose configuration is stored by TrueNAS and
is accessible to appropriately privileged NAS administrators; it is not an
encrypted secret store. Keep a secure private copy for disaster recovery.

The action checks the app does not exist, both datasets are mounted and empty,
a recursive appdata snapshot task is enabled, and the private bind address
exists. It records a nonsecret create-attempt fence in the MCP persistent
volume before the write. No automatic retries: if deployment fails or the
result is unknown, inspect TrueNAS jobs, app state and datasets manually. Only
after verifying there is no running job or app and no partial data should the
owner consider clearing the persistent attempt record; never clear it merely
to force a retry. No action exposes reset, update, delete or arbitrary shell.

The status action reports expected Git revision, live app state, selected
service image-tag matches and session-visible job metadata only. It does not
prove full Compose configuration equivalence, HTTPS, or application login.
Create only after CI, publication, manual deployment and Action control
refresh. Before production use, verify functional login and consistent
database backup and restore. The legacy Semaphore remains available until
the replacement is verified.


## Native Semaphore bootstrap

Enable SEMAPHORE_BOOTSTRAP_ENABLED=true privately and pass it through the
MCP Compose environment. Require verified HTTPS on the private Tailscale
Serve port 8443, a working token, and an empty SEMAPHORE_ALLOWED_TEMPLATES.
Call semaphore_bootstrap_truenas with confirmation
bootstrap:homelab-truenas-operations only on the new instance. It creates a
dedicated project, public HTTPS Git repository, no-auth key, empty variable
group and a Python smoke template. It re-reads resources, reuses exact
matches, rejects conflicts and does not update existing resources or run
tasks. Existing unrelated projects cause refusal. After bootstrap turn the
flag off, verify template settings and explicitly authorize only its exact
project/template pair before running. No host SSH key, host inventory,
schedules, credentials or backup templates are created. Repository main is
mutable; verify reviewed smoke source before execution, and use stronger
revision controls for future privileged tasks. The host backup helper must
run in an independently reviewed restricted execution context, not via
arbitrary root SSH or a Docker socket. Legacy Humboldt bootstrap is rejected
unless the original project ID and name match.


### Application migration preflight

The read-only truenas_app_host_resources action uses the documented 25.10
app.used_ports and app.gpu_choices RPCs. Only bounded port numbers, vendor,
description and reported usability are returned. Unknown is not port
availability or GPU absence. The fixed truenas_plex_migration_preflight
checks the already allowlisted legacy media paths, candidate config dataset
inventory, installed app identity, port 32400 and Intel GPU choices. It never
claims deployment readiness; source config, backup, image, container paths,
ACLs, host port listeners, GPU device permissions and functional tests need
separate verification. No new write RPCs, credentials, arbitrary Compose,
installation or upgrade actions. Existing Semaphore creation continues to
use its reviewed immutable revision and Git blob via a reusable internal
loader. See https://api.truenas.com/v25.10/api_methods_app.used_ports.html
and https://api.truenas.com/v25.10/api_methods_app.gpu_choices.html .

## Catalog-first applications

New read-only actions: truenas_app_mounts returns bounded middleware-reported runtime volume mounts, without raw application settings, mount options or credentials. Missing data is unknown. truenas_catalog_upgrade_preview requires an exact numeric target and reports offered versions without changing the app. Neither verifies effective permissions, GPU device allocation or health.

qBittorrent is the first fixed catalog create profile (community 1.4.24). Defaults disabled. Owner supplies TRUENAS_QBITTORRENT_BIND_ADDRESS privately (assigned RFC1918 IPv4 address) and may explicitly enable TRUENAS_QBITTORRENT_DEPLOY_ENABLED=true after reviewing the profile. No arbitrary app names, values, URLs, config changes or version selection. See official schema and template at https://github.com/truenas/apps/tree/master/trains/community/qbittorrent/1.4.24 and API model https://github.com/truenas/middleware/blob/master/src/middlewared/middlewared/api/v25_10_0/app.py. Exact catalog version must still be healthy and current at execution; changed versions require review.

Fresh empty POSIX config dataset appdata/qbittorrent and existing legacy data/download directory must both be owned by 1000:1000 with owner rwx and no extended ACL. Do not recursively change existing download ownership or ACLs to satisfy preflight; review actual directory contents, access and backups first. If migration of an existing qBittorrent profile/session is desired, do not use this action. Config is /config; downloads /downloads. Bridge networking, WebUI TCP 30024 and torrent TCP/UDP 51413 bound to the chosen LAN address, no public port forwarding or VPN provision, 2 CPUs/4096 MB. Set a unique strong WebUI password locally before use; catalog initial credentials appear in local app logs, never send to ChatGPT. Owner must separately verify host port availability, effective UID access, firewall, and whether old data may be used. Enabled recursive snapshots and independent replication configuration are required (not proof of backup success). Preflight is read-only. Create uses a persistent exclusive attempt fence in /data, exact confirmation create-fresh:qbittorrent:community:1.4.24, and the existing separate admin credentials. Inspect live jobs/apps before any owner-controlled retry; never automatically clear the fence.

No generic app.update, app.upgrade, app.delete, arbitrary Compose or automatic rollback. Upgrade execution is deferred until application-specific backup and recovery evidence and exact version policy are implemented.

Catalog bind validation: a configured DHCP address can be present in interface inventory but absent from the catalog's `app.ip_choices` static-address choices. Preflight now requires both. Unknown/malformed choices fail closed; never substitute a wildcard bind. An owner must separately arrange a supported static address safely, or defer deployment. A failed create remains fenced; review job and runtime state before any owner-controlled reset of the persistent attempt record.

## Network inspection

The official UniFi Network Integration API gains bounded read-only tools for networks, network IPv4/DHCP details, DNS policies (no TXT values), firewall policy summaries and address observations. The latter compares one IPv4 address to the configured subnet and pool and connected clients; it never establishes that the address is free or safe to assign. Offline devices, reservations, leases, secondary subnets and static hosts may be missing. Reviewed public API spec v11.0.97: https://developer.ui.com/network/v11.0.97 and https://github.com/Altered-Tech/unifi-openapi-specs/tree/main/network/v11.0.97 . Installed version may differ; validate live responses. DHCP reservation CRUD and port-forward inventory are not exposed by this reviewed official spec. No legacy API, login cookies, DNS/firewall writes, route writes or network changes are enabled; future additions require explicit review, supported endpoints and separate scoped credentials. Existing UniFi read key/configuration is unchanged. TrueNAS network configuration, routes and catalog bind choices are read-only. Before a static-address cutover, verify DHCP exclusions/reservations, existing leases and conflicts, gateway/DNS, local console access and rollback; do not change the management path through its own tunnel.


### Reviewed catalog profile interface

`truenas_catalog_profiles` lists exact reviewed profiles and backend enablement; `truenas_catalog_preflight` reads readiness; `truenas_catalog_create` requires the profile and its exact confirmation. The existing qBittorrent fresh-install gate is unchanged. To enable the migrated Audiobookshelf profile, set TRUENAS_CATALOG_CREATE_PROFILES=audiobookshelf-migration and TRUENAS_CATALOG_BIND_ADDRESS to the private static IPv4 accepted by the catalog. Separate admin credentials remain mandatory. No caller-supplied app values, raw RPC, shell, arbitrary paths, overwrite or upgrade. Native community version 1.6.27 / 2.38.0 preserves /config, /metadata, /podcasts and read-only /mnt/shared/audiobooks. Preflight checks exact restored dataset roots, nonempty owned database, matching recursive pre-install snapshots, private independent archive presence, library root mode, bind and catalog IP choices, app-reported port availability, snapshot and replication schedules, and persistent attempt fence. Owner must independently verify source stopped, original version, archive checksum, database integrity with target image, effective access, host listeners and firewall. Presence is not integrity. Exact confirmation create-migrated:audiobookshelf:community:1.6.27. Never replay after failure or ambiguous response; inspect jobs, apps and data first. Owner manually deploys image and refreshes actions; no self-redeploy.

## Reviewed custom profile dispatch and archive evidence

The custom profile list, preflight and create actions dispatch only to the
existing reviewed Semaphore initial-install and RomM migration implementations.
Their original per-app enable flags, exact confirmation, immutable source and
blob checks, preflight, persistent attempt fences and locks remain in force.
No arbitrary YAML, path, revision, upgrade or overwrite is accepted. Do not
enable create flags for already installed applications. New applications require
reviewed code, a pinned Compose definition and application-specific preflight.

The database archive evidence action checks only fixed Semaphore, RomM, Authentik and Mealie backup
directories under the independent Backup/system dataset. It returns bounded
latest archive filename timestamp, size, privacy metadata and freshness, with
no contents or raw paths. The 36-hour threshold is a daily-backup monitoring
heuristic. It does not prove dump integrity, scheduled execution or restore
success. Missing or inaccessible evidence is unknown, not an outage. No new
host runner permissions or arbitrary filesystem RPC are introduced.


### Mealie migration profile
Opt in by appending `mealie-migration` to the existing comma-separated
`TRUENAS_CATALOG_CREATE_PROFILES` value (do not remove other entries).
Uses the existing catalog actions and separate admin credentials; no new action
schema. The fixed profile pins Community package 1.9.23 / Mealie v3.31.0,
PostgreSQL 18, existing staged host paths and a generated database password.
It checks the exact staged portable ZIP and independent copy metadata,
ownership, empty destination database, app absence, future port availability,
snapshot and replication configuration. Owner must verify backup checksums,
source stopped, export counts and integrity separately. Preflight does not
inspect backup contents. Creates with web port **unpublished** to prevent
exposure of the default bootstrap account. Restore via reviewed owner-side
procedure, verify identities, then configure private access and OIDC separately.
The unpublished bootstrap uses a loopback base URL. Set the final private HTTPS URL separately before enabling access.
No arbitrary app values, no update/delete, persistent attempt fence.
Do not self-redeploy MCP. Disable the profile after creation.


## Reviewed recurring maintenance (RomM first)

Opt in once by adding `TRUENAS_MAINTENANCE_PROFILES=romm` to the
existing private MCP env file. Native cutover Compose already reads that
file; do not alter the existing separate admin credentials, connection or
tunnel. For legacy Compose the variable is explicitly passed through.
The upstream admin role must support SYSTEM_CRON_WRITE, APPS_WRITE and
snapshot creation; no generic RPC, command, cron ID, path, YAML, app name,
image tag, digest or job ID is accepted from the model. Existing read role
must support cron/query, filesystem metadata and app/query with config.
No automatic upgrade or additional administrative scope outside this profile.

1. List profiles and inspect `truenas_maintenance_backup_preflight` for romm.
   The existing owner-installed cron must be enabled, run as root and have
   exact original installed command `/usr/bin/python3 /mnt/USB_Storage_Space/appdata/backup-runner/romm_db_backup.py backup` (or the same command with `-I` immediately after `python3`). The preflight reports fixed diagnostic codes when the command or protected metadata cannot be verified.
   The script and all ancestors must have canonical paths, root ownership,
   no extended ACL or group/other write permission. Check actual installed
   bytes against the previously reviewed helper separately; metadata is
   not source integrity. Do not rewrite cron or relax permissions just to
   satisfy preflight. No command text returned.
2. Run `truenas_maintenance_run_backup` with profile romm and confirmation
   backup:romm. It submits cronjob.run with skip_disabled true. Inspect
   `truenas_maintenance_status` for the tracked job and a newer nonempty
   private archive; helper completion marker and dump exit status are
   checked by the reviewed local helper. This is not a restore test.
3. Read upstream 5.5.0 and 5.5.1 release notes; verify the private env/config
   locally without printing secrets (especially empty OIDC_AUTH_PARAMS,
   Demozoo, config block types, and save sync). Update only after confirming
   release config review. Pin Docker Hub 5.5.1 index digest
   sha256:9cf791699654b73f94de5bb4d2433561023f2038738e9b484fe531a54980264b.
4. `truenas_maintenance_update_preflight` compares installed custom Compose
   privately to the original immutable reviewed source, including env_file
   paths, bind address, all runtime bind mounts, running 5.4.1 and MariaDB
   13.0.2 exact pins. If drift, stop and review source; do not overwrite.
   Requires a tracked successful backup with newer archive within two hours.
5. `truenas_maintenance_update` requires confirmation
   update:romm:5.4.1:5.5.1 and release_config_reviewed=true. It takes five
   individually verified nonrecursive snapshots of the RomM parent, database,
   resources, Redis and shared legacy dataset. These are crash-consistent
   snapshots, not atomic across datasets, not independent backups. The
   independent logical dump is required. Sends only the reviewed structured
   Compose with the application image field changed to app.update. TrueNAS
   may recreate the unchanged DB container; brief downtime expected. Do not
   restart during migrations. Verify tracked job, runtime image, login, saves
   and game scan/download. No automatic rollback: app image downgrade alone
   is not DB rollback; shared legacy dataset rollback could destroy unrelated
   newer writes.
6. Persistent receipt files under /data record attempted jobs before submit
   and job IDs after acceptance. Ambiguous or failed operations fail closed;
   inspect live job/app state and snapshots before any owner-controlled
   reset. No delete, rollback, raw logs, self-redeployment or arbitrary
   shell access. Job IDs/metadata can expire. New release profiles require
   a reviewed source change, not a generic latest/auto-update tool.

Official references: https://api.truenas.com/v25.10/api_methods_cronjob.run.html
and https://api.truenas.com/v25.10/api_methods_app.update.html ;
https://github.com/rommapp/romm/releases/tag/5.5.1 and
https://github.com/rommapp/romm/releases/tag/5.5.0 .


### Aggregate snapshot monitoring

`truenas_snapshot_summary` is a read-only, no-argument diagnostic that
uses the existing authenticated read session and fixed snapshot-query
and alert-list methods. No credential, method allowlist or write gate
changes are required. TrueNAS 25.10 documents a maximum query limit of
10,000 (https://api.truenas.com/v25.10/api_methods_pool.snapshot.query.html).
Use up to four pages of 5,000 snapshots ordered by id, requesting
creation/used properties, and a count-only query before and after.
The existing 30-second RPC and 8 MiB WebSocket bounds remain in force;
the inventory scan has a 90-second overall deadline. No snapshot
identifiers are returned to the caller. Reject short pages, duplicate
or non-increasing IDs, invalid count responses and changed counts.
This is not an atomic inventory: equal-count concurrent changes can
escape detection. Transport or consistency failure is unavailable
telemetry, not zero snapshots; do not relax credentials or bounds.

Report total_snapshot_count only when inventory_complete is true.
For a capped inventory, api_count_before_and_after is the matching
API-reported count, while observed_snapshot_count and age/usage/group
aggregates cover at most 20,000 scanned records. Age buckets
are elapsed time from ZFS creation, not scheduled expiry; missing or
invalid properties remain unknown. The response includes up to 100
pools, 15 top datasets and 30 top subtrees (pool and first-level dataset),
with observed group counts to disclose omitted groups. Individual
snapshot used-byte sums are not the dataset usedbysnapshots property,
total unique space, or an estimate of deletion savings; missing values
are counted explicitly. SnapshotCount alert metadata includes dismissed
state; alert read failure is unknown, not an empty healthy inventory.

After CI, owner-controlled image deployment and Action control refresh,
compare the aggregate count to an independent local ZFS inventory and
check age buckets and alerts. Include the read in routine Health Watch
assessments only after live verification. Do not infer retention failure
from a high count alone, delete snapshots, or redeploy the active MCP
tunnel. Track normal expiry across configured source and replica
retention windows. No automatic snapshot deletion is implemented.


### Restore verification evidence

truenas_database_restore_evidence accepts only semaphore, romm, authentik
or mealie. The updated owner-installed weekly runner publishes private
two-byte markers under Backup/system/database-restore-evidence/markers,
encoding fixed outcome categories, check time and tested archive timestamp.
The private JSON reports remain unchanged in format. Only the previous
validated marker of the same app/slot is retired; no archive is deleted.
Marker mtime matches the corresponding JSON report mtime. The MCP reader
uses only existing dataset query, stat and listdir methods; validates
canonical paths, mount IDs, private ownership/mode, ACL absence, file
size, link count, UTC timestamp and duplicate/changed inventory; returns
latest attempt and last-success age separately. No contents, arbitrary
path, download job, new credential or write RPC is exposed. This is
metadata of owner-run tests, not independent restore or scheduler proof.
Publication is not transactional across files; a crash can leave mismatch
or duplicate markers, which must be treated as unavailable, not success.
It cannot establish that a tested backup still exists, original grants,
full app recovery or that a new scheduled run rather than manual execution
created a marker. Eight-day freshness is a reporting threshold for weekly
tests; use the actual Sunday schedule and a bounded grace period too.
Install the updated weekly script and verify a manual run before deploying
the MCP image and refreshing the new action. Do not change existing cron
or automatically redeploy the active tunnel. Compare all four live results
to the private owner-run output before updating Health Watch.

### Reviewed RomM 5.5.1 to 5.5.2 maintenance (supersedes 5.5.1 profile above)

The existing romm profile now targets only 5.5.1 to 5.5.2. Upstream
https://github.com/rommapp/romm/releases/tag/5.5.2 includes migration
collation, scan memory, firmware and metadata fixes. Docker Hub
5.5.2 multi-platform index digest is
sha256:2a25d29b01e74189b6d64565a9a71ca4c5bd578a2acf45abdc13477599da7076
(also published in upstream GHCR). Keep MariaDB 13.0.2 exact pin.
The current Compose must match the original immutable source with only
the previously reviewed 5.5.1 application image substitution, including
runtime mounts and service state. Review private env/config locally; no
secrets returned. Confirm backup:romm:5.5.2 for a new tracked backup,
then update:romm:5.5.1:5.5.2 with release_config_reviewed=true after fresh
backup and preflight. Five fixed snapshots use before-romm-552 names.
Separate release-specific receipt files preserve the prior release's
receipts; any present prior receipt must be valid and terminal SUCCESS.
Never reset ambiguous receipts or reuse an older backup authorization.
No broadened credentials or write methods. Source review, CI, owner
deployment, live backup and update job status and functional checks are
separate gates. Application downgrade alone is not DB rollback; never
automatically roll back shared datasets. The backup helper continues to
require the same MariaDB version and mounts. See storage_backups KB
for isolated restore evidence, which is not full app recovery.


## Candidate reusable catalog patch maintenance (Authentik first)

Default disabled; owner may opt in with TRUENAS_CATALOG_UPGRADE_PROFILES=authentik
and existing separate admin credentials. No generic app admin allowlist change.
Only the next upstream patch in the same release series is supported, with
explicit catalog source and target versions; other apps and larger jumps
require reviewed profiles. The three actions are catalog_patch_preflight,
catalog_patch_step and catalog_patch_status (truenas_ prefix). Preflight
checks exact services and mounts, source catalog identity, offered target,
healthy pools, recent independent snapshot identities for each of four
persistent datasets, recent restore evidence and a fixed protected root
backup cron. Installed helper bytes and private recovery configuration
must be reviewed separately. No secrets or raw configuration returned.

Each stage requires exact confirmation catalog:authentik:SOURCE:TARGET:ACTION
where ACTION is backup, upgrade or postbackup. Verify successful tracked
backup plus new archive within two hours. Before upgrade review upstream
release notes, target catalog's actual database image and private config,
and recovery material including Authentik secret key; attest the reviewed
PostgreSQL 18.x trixie tag explicitly. Target database image review is an
owner/agent review gate, not independently established by middleware
upgrade summary. Upgrade submits only the exact offered catalog version,
empty values, and disables native hostpath snapshots because the profile
takes and verifies four fixed nonrecursive snapshots itself. Those
snapshots are crash-consistent, not atomic or independent. No rollback
or direct downgrade. Never interrupt migration. Check job and running
target version, service images, mounts and reviewed DB tag, then execute
the protected backup helper again and verify fresh archive metadata.
Owner must test login and dependent OIDC applications separately.
Persistent per-release receipts block replay and later releases when a
prior outcome is unresolved. No automatic updates or generic RPC.
CI, owner deployment, action refresh, live preflight and actual execution
are separate gates; this source change alone proves none of them.


### Historical appdata snapshot retention audit (read only)

The owner verified that one old non-midnight hourly snapshot and its local
replica both show "Will not be destroyed automatically" in TrueNAS 27.0.1.
Current daily schedules and replication remain unchanged. The new
truenas_snapshot_retention_audit tool uses only the existing read methods.
See https://api.truenas.com/v27.0/api_methods_pool.snapshot.query.html for
extra.retention, extra.holds and selected ZFS properties. A null retention
field means no reported snapshot expiry; it does not prove replication
retention cannot prune the destination. Missing data is unknown.

The fixed audit roots are SATA appdata and Backup/appdata, with 14/30-day
elapsed review windows respectively. Preserve midnight and 06:00 points,
all manual/unrecognized names, holds (including userrefs), clones,
deferred destroy, unknown dependency or retention metadata, newest
snapshots and all points at/after the latest fresh common midnight
GUID/creation identity for each dataset. In-window source hourly points
also require an exact independent counterpart. A matching expected local
replication topology and retention policy are prerequisites to even
classify a review candidate; no result is deletion authorization.
Scan at most 20,000 snapshots in ordered pages of 2,000, with count and
policy-summary checks before/after; non-atomic, time bounded, fail closed
on incomplete or changed inventory. Output counts and bounded examples,
not a bulk-delete manifest. No writes, schedule changes, new credentials,
arbitrary paths or deletion action. Confirm API behavior and samples
against the owner UI after manual image deployment and action refresh.
Actual cleanup requires separate review of the exact candidate manifest,
all dependencies and replication status, explicit owner authorization,
and post-cleanup backup verification. Do not enable hourly tasks merely
to force expiry or delete manually by age alone.


#### Dependency-format follow-up

The initial live audit classified 4,274 source hourly snapshots older than
14 days as unmanaged, but all had unknown dependency metadata. It correctly
returned zero review candidates. Do not infer empty holds or clones from
that result. The revised parser accepts explicit scalar and typed list/
boolean encodings of ZFS properties, checks agreement among available
rawvalue/value/parsed representations, and still blocks absent, conflicting
or unrecognized evidence. An extended JSON-RPC datetime is also accepted
for a recognized retention source. Remaining unknowns include bounded
encoding counts only, without exposing hold tags or clone paths. Check
live output against actual TrueNAS responses before approving cleanup.

All source review candidates, even those older than the destination's
30-day window, now require a matching independent hourly snapshot GUID and
creation time. The audit returns deterministic candidate count and SHA-256
manifest identity per root. Optional candidate_dataset and candidate_offset
return at most 100 exact name/GUID/creation entries for one dataset in the
fixed audit roots, plus dataset and root digests. Each page recomputes the
bounded inventory; compare digests to detect changing candidate sets.
An aggregate or page digest is not a deletion authorization or an atomic
ZFS inventory. No deletion action was added. Revalidate actual dependencies,
policy, current common replication base and independent recovery before
any separately authorized cleanup.



## Rolling custom image maintenance and operational readiness (candidate)

The draft adds the following tools. They are not deployed or live-validated
by this change. No new generic RPC, Docker socket access, shell, unrestricted
filesystem access, or credentials are required.

- `truenas_rolling_image_preflight(profile)`: Semaphore and RomM fixed
  rolling references; bounded HTTPS Docker Hub manifest resolution and
  SHA-256 verification of the selected Linux amd64 platform. Local cached
  tag identity is separate from actual running image identity.
- `truenas_rolling_update_plan(profile, service)`: private image-only Compose
  diff, with a SHA-256-bound plan if identity and recovery evidence are
  complete. Pin non-target services to their observed source digests so
  an unrelated mutable tag cannot advance. Unreviewed prepare-service
  image blocks Semaphore plan completion. Return no private YAML.
  Application/DB release review, stopped consistent snapshots, exact version
  verification and execution/recovery stages are still required; this tool
  never authorizes a write.
- `truenas_routine_backup_preflight/run/status`: repeatable fixed existing
  Semaphore and RomM backup helpers. Requires explicit private opt-in
  `TRUENAS_ROUTINE_BACKUP_PROFILES=semaphore,romm,authentik,mealie`, existing separate admin
  credentials, one root-owned protected exact enabled cron helper, recent
  successful restore evidence, explicit installed helper review, and fresh
  plan-bound confirmation. The latest per-profile receipt is persisted
  before submitting; failure or unknown outcome blocks repetition. Only
  successful tracked job and new archive metadata completes the receipt;
  this does not independently restore the archive or establish exclusive
  causal attribution to the job. Keep helper locks, and review any
  unresolved receipt locally. No reset/replay tool.
- `truenas_restore_memory_readiness(hours)`: valid sample counts below the
  existing 4 GiB guard, latest freshness, and separate ARC size. Missing
  or stale samples are unknown; sample counts are not continuous durations.
  Never lower the restore guard or infer OOM/process attribution.
- `truenas_media_acl_preview(relative_dir, uid)`: fixed Media dataset
  allowlist, symlink and mount checks; a single directory POSIX ACL preview
  preserves other principals' effective permission bits when enlarging a
  mask. Shows direct user/owner access along ancestors and whether default
  ACL inheritance exists. No group membership or effective SMB test; no
  ACL mutations or recursive apply. Existing diagnostic tools retain their
  original depth limit; only this fixed Media preview supports up to 12
  bounded path components. Do not change ownership or blanket chmod.
- `truenas_nvme_migration_preview("audiobookshelf")`: candidate config and
  metadata dataset moves; verify current exact bind mounts, source leaves,
  target absence, pools and recent replicated source identity; preserve
  podcasts and audiobooks on SATA. SQLite consistency, target parent,
  independent target replication, exact config and staged switch remain
  required. No migration write or generic path substitution.
- `homelab_application_readiness(app)`: fixed authenticated Semaphore
  project/template/task reads or RomM platform and small catalog-page
  queries. Reports runtime separately, no task execution, login, playback
  or complete idle proof. Task history now sorts by numeric task ID
  descending rather than assuming upstream order.

### Trusted running image evidence (owner-run)

TrueNAS v27 app.query and container_ids report references and container IDs,
not immutable running image configuration IDs. See
https://api.truenas.com/v27.0/api_methods_app.query.html and
https://api.truenas.com/v27.0/api_methods_app.container_ids.html .
Install the reviewed `scripts/truenas/rolling_image_evidence.py` on the NAS
in an owner-protected location after verifying its source and file hash.
Run locally as root, once for the exact profile under review:

```sh
sudo /usr/bin/python3 -I /path/to/reviewed/rolling_image_evidence.py semaphore
```

The helper only inspects the exact expected running Compose services using
fixed Docker metadata fields and publishes nonsecret root-private identity
markers on mounted Backup/system. It does not read environments, execute
container commands, pull images or modify the app. The diagnostic verifies
marker names, age (15 minutes), file metadata, current live container IDs
and matching cached repository digests. Missing, partial, stale or
ambiguous evidence fails closed. No owner helper installation or cron is
performed by this PR. Do not grant MCP Docker socket access.

### Execution boundaries

Before rolling image mutation is implemented and enabled, establish
version/major-series compatibility, exact installed backup and restore
helper bytes, cached rollback image retention, tracked fresh backup,
independent snapshot identities, stopped consistent snapshots and current
idle/dependency review. Preserve non-image configuration exactly. The
image-only plan may replace mutable tags with digest-pinned tags; this is
a proposed policy choice requiring owner review, not an automatic change.
Backup helpers currently enforce tag/major/series and mount checks; restore
verifier requires reviewed cached image pins and a wrapper hash. Review
them together when a database image changes; do not weaken those checks.
Keep prior restore images until new recovery evidence exists. Never run a
blind whole-stack pull or use Semaphore to orchestrate its own outage.
No automatic rollback or retry after ambiguous writes, no ACL write
endpoint, no generic migration, and no self-redeployment. Source review,
CI, production image publication, owner-controlled deployment, Action
refresh and live positive/negative tests remain separate gates.


### Audiobookshelf two-leaf NVMe pilot (candidate)
Separate from the completed qBittorrent receipt. Reviewed installed catalog version 1.6.29 / application 2.39.0 only. No upgrade during migration. Owner must create only the empty NVMe/appdata/audiobookshelf parent (not either destination leaf), review the native recursive snapshot/replication association, retention and exclusions, and verify independent source recovery and no external writers. Read-only truenas_abs_nvme_preflight must pass all checks before any stop. The fixed profile is disabled unless TRUENAS_NVME_AUDIOBOOKSHELF_ENABLED=true; owner must explicitly enable audiobookshelf in TRUENAS_ADMIN_APPS and both exact SATA config/metadata leaf datasets in TRUENAS_ADMIN_SNAPSHOT_DATASETS, retaining unrelated scopes. No generic replication or shell access. Owner deploys independently; refresh approved tool set.

Stages are stop, copy-config, copy-metadata, switch, start, each exact nvme:audiobookshelf:<action> confirmation. Wait for verified SUCCESS and inspect status after each. The two copy stages snapshot stopped source leaves, issue fixed nonrecursive local replication into absent paths and record GUIDs. Source and received snapshots must be latest, same GUID and zero written bytes since snapshot, with identical root permissions and reviewed filesystem properties. No overwrite, destroy, forced receive, automatic retry, or receipt reset. Exact private source/target configuration hashes bind a two-path-only switch; only explicit generated metadata is excluded for post-switch user-value checks. Keep audiobooks and podcasts on SATA with original settings. Catalog update may start app itself; do not issue redundant start.

Before switch, owner runs the reviewed scripts/truenas/audiobookshelf_nvme_sqlite_review.py on TrueNAS as root with the exact receipt snapshot name as its sole argument after both copies complete with app stopped, verifies matching database and present WAL/journal bytes and integrity_check=ok on separate private scratch copies. This is owner evidence, not independently attested by MCP; do not set sqlite_reviewed or recovery_reviewed without actual results and no external writers. The helper fails closed if database location, size, ownership/mount assumptions, SQLite compatibility, or stopped state are wrong. No source/target SQLite writes or data disclosure. Use explicit recovery review at stop and switch. Retain original datasets and snapshots; no source cleanup on completion. Confirm library, login, playback and listening progress manually, verify both actual NVMe leaf replica snapshot identities after cutover (not merely parent job), then remove temporary opt-in and scope. If any stage fails or job identity is uncertain, stop and inspect; do not replay or use generic start to bypass a guard. Candidate source implementation and offline tests only; production app config shape, task association and job argument formats must be confirmed live before use.

### On-demand backup extension (candidate; no live enablement)

Routine backup profiles now include Authentik (installed app authentik-catalog) and Mealie. Only exact protected root cron commands for the fixed helpers under backup-runner or the corresponding exact reviewed Backup/system directory (authentik-recovery for Authentik, mealie-backup-runner for Mealie) are accepted; no caller-supplied path or cron ID. Preflight still requires recent successful restore evidence and a previous archive. Keep the existing helper review and receipt fences; don't expand privileges when preflight fails.

New truenas_snapshot_backup_preflight/run/status profiles are nvme-appdata (existing task 7 / replica 3) and personal (existing task 5 / replica 2). Default disabled. Enable only reviewed profiles in TRUENAS_SNAPSHOT_BACKUP_PROFILES plus the existing separate admin credential gate. No direct replication.run or arbitrary task IDs. Require exact policy, healthy pools, bounded matching dataset inventory, recent matching replica baseline, fresh plan confirmation and explicit owner review of retention/replication impact. This runs the existing snapshot task, which can expire snapshots under its configured retention and automatically trigger existing replication. Do not run during other storage/backup maintenance; manual and scheduled external jobs are not serialized by MCP. TrueNAS 27 returns null, not a job ID. Durable pending receipt before call; no replay on ambiguous result. Status verifies all included source and destination snapshot GUID/creation pairs newer than submission, matching policy and finished replication; not exclusive causal attribution or restore proof. SATA appdata scheduled replication is excluded until separately reviewed; no policy changes or direct replication invocation. Empty/changed/unavailable policy fields fail closed. Verify read-only preflights on actual deployed version before enabling any writes.

SQLite review now accepts only the fixed migration receipt snapshot name, verifies latest exact read-only ZFS mounts, matching GUID and zero written since snapshot before/after scratch DB/sidecar review; no dataset property changes. This does not authorize replay of completed Audiobookshelf migration. Preflight reports effective admin scope readiness without revealing credentials. Keep existing owners and source recovery points. Audiobookshelf major update deferred until official TrueNAS catalog release.

### Guarded Semaphore application-image pilot (candidate, disabled by default)

This first execution profile is limited to the Semaphore web/application service. PostgreSQL and prepare must already be pinned and remain byte-for-byte unchanged in private Compose. RomM, database image changes, catalog updates, control-plane MCP/tunnel updates and major release migrations are not covered. No generic app update, arbitrary YAML, paths, registry targets, rollback or command execution. The separate TRUENAS_ROLLING_SEMAPHORE_ENABLED=true and existing separate admin gate are required; do not enable until reviewed, deployed and read-only preflight verified. Never expand the general protected-app allowlist for this pilot.

1. Inspect current rolling preflight and image-only plan. Publish fresh owner runtime image identity markers using the reviewed existing helper. Verify release notes, exact source/target image and compatibility with unchanged prepare/database, configuration, env files, encryption secret and recovery copies. No change when running image IDs match. Tags alone are not running identities. Review workload downtime and ensure no tasks, updates, restores or storage maintenance are running.
2. Run the separately approved routine Semaphore logical backup and verify COMPLETE, including latest archive metadata and recent restore evidence. The tracked archive must remain latest and within two hours. Owner stops Semaphore cleanly (including database), confirms quiescence and no other writers, creates the two exact nonrecursive recovery snapshots on NVMe/appdata/semaphore/config and /database using the name returned by rolling execution preflight (before-rolling-semaphore-<backup job ID>), preserves private Compose/env recovery material and previous images, restarts the original app and publishes fresh runtime identity markers. This version does NOT stop the app or create snapshots; snapshot metadata cannot prove prior quiescence. Recent matching independent NVMe task 3 replicas of the Semaphore parent, config and database datasets and healthy NVMe/Backup pools are separately required; the new cold snapshots are local, not a verified independent copy. Retained SATA snapshots and replicas never satisfy this gate. The old SATA receipt format fails closed; preserve any historical receipts for owner review, never delete them to bypass fencing.
3. Run truenas_rolling_execute_preflight(profile="semaphore"), confirm the digest-bound plan and exact recovery points. Requires exact service mounts, no build/extends/includes/named-volume indirection, pinned unchanged database/prepare, fresh owner identity markers, exact private config hash, matching prior backup and snapshot identities, and no unresolved earlier receipt. Do not treat preflight as authorization. Submit truenas_rolling_execute only with explicit owner approval, exact fresh confirmation, release_reviewed=true and recovery_reviewed=true. The latter attest actual owner review, including quiescence during snapshots and private recovery material. It calls only app.update for Semaphore, with internally reconstructed image-only Compose. A job may recreate the unchanged database container. No automatic rollback or retries. No raw private Compose is returned.
4. Check truenas_rolling_execute_status using the plan ID. Accepted is not complete. Re-publish fresh owner markers once running. Require tracked job success, exact installed config, fixed mount inventory, unchanged prepare reference, and expected running application and database image config IDs. If normalized private config differs, fail closed; no bypass. Once VERIFIED, owner tests login, projects/templates and representative operation; run a separately approved routine post-backup started after runtime verification. Then truenas_rolling_execute_finish with exact finish:semaphore:<plan ID> and functional_reviewed=true records COMPLETE. Latest dump is not individually restore-tested. If any failure or ambiguity, preserve receipts and recovery points and inspect manually; no replay or automatic restart. No cross-tool or external maintenance serialization; owner coordinates maintenance.


### Restore memory window diagnostics

The existing read-only truenas_restore_memory_readiness(hours=1..24) now also reports a recent 15-minute window and completed UTC-hour windows of the same reported available-memory series. Each includes valid sample count, observed minimum, number below the existing 4 GiB threshold, and largest observation gap including window edges. A gap greater than 120 seconds, no observations, or incomplete hourly coverage is not affirmative evidence. Candidate hours only identify covered windows in which all reported samples met the threshold; reporting points may themselves be averaged, not instantaneous minima. Convert UTC hours to local time for schedule review, observe multiple days (including the actual weekly restore window), and check backup/replication and workload conflicts. Do not infer continuous safety or reschedule based on one day.

The real owner-installed restore verifier still checks /proc/meminfo MemAvailable >= 4 GiB at execution. ARC is reported separately; do not add ARC bytes to available memory or assume immediate reclaimability. This change does not alter the verifier, cron, ZFS tuning, cache, restore job permissions, or memory guard. It never authorizes execution. For an owner-side read-only diagnosis compare actual MemAvailable and /proc/pressure/memory with available ARC kstats (size, c, c_min, c_max) at the intended restore window; verify installed kernel/driver semantics before considering any separate reviewed tuning. No cache flush or automatic ARC limit change.

### RomM recovery inventory (read only)

`truenas_romm_recovery_preflight()` accepts no arguments and checks the exact reviewed two-service mount inventory before and after other reads. Following the Dec 23 owner-verified cutover it requires exact NVMe/appdata/romm mounts for database/resources/Redis and the original SATA legacy library/assets/config binds. It verifies NVMe source dataset roots, recent matching GUID/creation identities for the parent and three leaves using only local replication task 3 to Backup/NVMe-appdata/romm, fresh logical archive metadata, recent isolated restore evidence, fixed protected private env metadata on source and replica, legacy bind directory metadata and the existing legacy cron schedule. Missing, changed or ambiguous evidence fails closed. No private file content, arbitrary path, volume identifiers, raw config or cron commands are returned. No new RPC or permissions are required.

The legacy library/assets/config share one large dataset; a local snapshot or configured cron does not establish current independent file coverage. The /romm volume is not classified by this action; owner-side inspection before cutover found empty shadowed directories, but this is not live evidence about the current volume. Keep the classification gap explicit and do not delete the volume. Inspect its actual data owner-side without printing credentials, filenames or contents to MCP. Review the exact existing legacy backup selection and latest successful completion; verify an independent recoverable copy of necessary data, saves and configuration. Verify current private env recovery and preserved Compose/image references privately; metadata on both sides is not proof of matching content or effective runtime settings. Use a separate reviewed owner-side diagnostic if metadata is insufficient. The owner passed a reduced isolated application smoke test before cutover; this does not establish full application recovery, SSO or current data recovery. The action cannot ingest that owner evidence. False owner-only evidence fields mean not verified by this action, not failed owner tests. The current NVMe replication baseline must be established; old SATA replicas must never satisfy it. The read-only RomM rolling-image preview uses the same current NVMe replica check after exact mount verification. No Semaphore execution scope changes. The historical owner diagnostic and exact hash-pinned smoke-test helper are unchanged and must not be run as a current-layout capture without a separate reviewed adaptation. Even with all metadata checks true, execution_ready remains false and the unresolved gaps remain explicit blockers. Do not update, migrate, delete, prune, or expand permissions based on this inventory.

### Guarded SATA appdata backup (candidate)

The separately opt-in `sata-appdata` profile uses existing recursive snapshot
task 3 (USB_Storage_Space/appdata, 00:00, 14 days) and replication task 1
(Backup/appdata, scheduled 04:00, local recursive PUSH, custom 30 days).
The existing NVMe and Personal automatic paths are unchanged. The raw
policy must match exactly, including task association, no exclusions and
no from-scratch replication; the projected live inventory alone does not
verify all these fields. Preflight requires healthy pools, capacity,
matching bounded source/replica inventory and recent matching baseline
GUIDs, clear receipts, and no session-visible maintenance. Owner checks
external work and retention before each phase; existing policy can expire
old snapshots. Do not change policy to force a pass.

After owner deploys the reviewed image and refreshes approved actions,
test the read-only SATA preflight before enabling the additional literal
profile in TRUENAS_SNAPSHOT_BACKUP_PROFILES (preserve existing profiles).
No new credential or privilege grants. Run with fresh confirmation and
policy_reviewed=true. Null snapshot acceptance is not completion.
Status either verifies automatic completion or returns a separate exact
replication_confirmation only after all newer source snapshot GUIDs
and the preceding replicated baseline are verified. The new fixed
truenas_snapshot_backup_replicate action accepts only sata-appdata,
rechecks policy and the confirmation, records the exact source points and
durable pending receipt, and dispatches replication.run [1]. Status
checks the exact returned job ID/method/arguments/start time through the
existing admin session and requires SUCCESS, unchanged policy, unchanged
confirmed source GUID/creation pairs, matching replica GUID/creation pairs
and matching finished task state before COMPLETE. If automatic replication
already finishes, no additional replication is needed. Failed or ambiguous
submission, missing job metadata, drift or conflicting maintenance blocks
replay; owner review only. No generic RPC, arbitrary task ID, retention
edit, direct deletion or self-redeployment. Backup is local and
crash-consistent, not an application restore. A scheduled/external job
can race the checks; do not infer exclusive causal attribution.

### Independent PCTX paired release pilot (candidate; disabled by default)

Only the existing native custom app homelab-pctx is eligible. The separate
administrative homelab-mcp app and the PCTX tunnel pin are never update targets.
Generic app lifecycle actions also protect homelab-pctx. No arbitrary YAML,
registry, application name, shell, host access, credentials or RPC forwarding.
Set TRUENAS_PCTX_RELEASE_ENABLED=true only after the owner has deployed the
reviewed administrative image, refreshed the existing private action snapshot,
verified read-only plan compatibility and explicitly chosen to enable this
separate backend write gate. It defaults false; existing separate TrueNAS
admin credential gate remains required. No new PCTX network access or privileges.

1. Verify the exact reviewed main merge commit, successful PCTX release push
   workflow and its publish logs (both digests). Supply only commit SHA and
   both sha256 digests to pctx_release_plan. The no-argument preflight checks
   the current baseline even when no new release is available. Fixed public GitHub and
   GHCR endpoints verify the successful main workflow and its successful validation/publication jobs, both commit tags,
   manifest content hashes and Linux amd64 index descriptors. This is not
   signed provenance or proof of immutable tag history. Owner must verify
   the published pair against CI logs and release content. Public package
   visibility, registry connectivity and rate limits can block the plan.
2. Read current exact saved native Compose privately, with three running
   services, reviewed four networks, raw private env files and no host
   mounts or published ports. Only the two image values may change.
   Require healthy NVMe and Backup pools, recent exact source/replica
   snapshot GUID/creation from finished task 3, read-only independent replica
   and root-private env file metadata on both datasets matching size/mtime
   no newer than the replica. This is not byte equality, runtime image ID
   attestation, saved native Compose backup or comprehensive isolation proof.
   Preserve a private copy of the actual current Compose and all env files;
   compare file bytes privately and confirm previous pins are recoverable.
3. Review the exact plan, expected downtime and recovery; avoid concurrent
   UI/other maintenance changes. Explicitly approve the exact plan confirmation
   and both release/recovery reviews before pctx_release_apply. Recompute
   the plan, reject prior unresolved receipts and active app.update jobs,
   recheck source config/container identities and recovery immediately before
   submission. Persist a private mode-0600 PENDING receipt in /data before
   one fixed app.update call. Preserve receipts. In-process serialization
   and rechecks are not atomic compare-and-swap against outside UI changes.
4. Use pctx_release_status to verify the tracked job ID, method, target and
   time plus current exact saved config and reported running references and
   no mounts. Separately test both MCP connectors, actual image IDs,
   environment/network/security settings and targeted isolation, including
   forbidden connectivity. Owner approves functional/isolation review
   and exact finish:pctx:<plan_id> to close the receipt. Do not equate
   job success with a verified deployment. No claim of full recovery.
5. Rollback plan/apply are deliberately limited to an exact prior release
   whose target config and running refs still match. A pending receipt is
   eligible only when its tracked update job succeeded; do not falsely mark
   a failed functional/isolation test complete to obtain rollback access. Check both
   previous pinned manifests remain available; reconstruct the exact prior
   config by changing only the two images; require fresh recovery and a
   separately approved rollback confirmation. Track and finish identically.
   A completed, exact linked rollback resolves the original pending fence
   without rewriting its historical receipt. Failed update jobs, missing jobs,
   drift or uncertain submission require independent
   owner UI/console recovery; no automated retry, force, reset, receipt
   deletion or rollback of unknown state. The unresolved receipt blocks
   future writes pending owner investigation. Retain stopped original
   standalone pilot and recovery bundle; never run parallel tunnel identities.

This release does not enable any write, update an app, change the published
PCTX diagnostic catalog, or refresh connector permissions by itself.
