# Storage and Backups

## Current storage (November 27, 2026)

TrueNAS is the authoritative storage platform. The former NFS LXC root filesystem dataset `USB_Storage_Space/subvol-105-disk-1` contains the real data under its data directory. **Never delete this dataset.** The original four 2 TB SSD RAIDZ1 pool was cleanly exported and imported intact; preserve existing snapshots, POSIX ACLs and compatibility. Temporary native NFS bridges legacy clients; prefer direct local dataset mounts for migrated apps. Do not blanket chown/chmod or upgrade ZFS features without a reason.

Independent single-drive USB pool `Backup` has sibling datasets files, applications and system. Old PBS backups were explicitly considered disposable by the owner; the USB SSD was reformatted for this purpose. Full media backup is not available; RAIDZ1 and same-pool snapshots are not independent backups.

## Coverage and schedule

- Personal files and audiobooks copied to Backup/files; apps, configs and ansible_data copied to Backup/applications. Movies, TV and downloads excluded for capacity.
- Owner-provided November 27 checksum dry runs verified 3,538 regular files (about 295 GB logical), with zero transfers and exit status zero. This does not prove all application databases are covered.
- Primary legacy dataset snapshots hourly, retained 14 days. Backup pool recursive snapshots daily at 06:00, retained 30 days. Both reported successful November 27 via live MCP.
- Native root cron runs independent file backup at 02:00; checks mountpoints before copying, preserves numeric ownership/ACLs/xattrs, deliberately omits delete. Owner supplied successful journal completion November 27. Cron configuration and middleware jobs alone cannot prove ordinary scheduled execution.
- Owner manually exported TrueNAS configuration including secret seed to separate private storage; do not publish it.

## Remaining protection

The representative restore and legacy checksum verification passed (see evidence below). Hourly recursive appdata snapshots, retained 14 days, have reported successful runs. Independent recursive appdata replication has succeeded; see latest evidence below. Protect PostgreSQL/MariaDB using consistent logical backups, plus application assets and configuration. Monitor capacity/retention, automate private system configuration exports, consider offsite copies of irreplaceable files. Verify backup results and restore evidence separately; never imply scheduled jobs guarantee recovery.

Live APIs are authoritative for current pool health, capacity and snapshots. Report missing cron/journal, restore, SMART or per-file ACL coverage honestly. Preserve backups and data when retiring legacy compute.


## Verified runner evidence (November 27, 2026)

Native Semaphore project 1, restore task 2: 53,805 bytes restored to a
private temporary file, SHA256 matched backup and source; temporary file
removed. Verify task 4: 17m13s, both selected groups returned rsync exit 0
and zero regular files needing transfer. No deletion or synchronization
writes. These checks do not establish metadata-only equality, extra
backup-file status, database consistency, full media coverage or offsite
recovery. The initial verify task 3 failed before reporting results; the
retry passed, but the original cause is not established.

Both pools reported ONLINE on subsequent inventory; independent backup
pool had about 634 GiB available. Native appdata held about 17 MiB including
snapshots, with Semaphore config and database child datasets. Native
replication configuration was absent at inspection. Use separate private
backup destinations and never overwrite the existing legacy copies. Preserve
Semaphore encryption settings with its database, and protect copies of SSH
keys and config from disclosure. See scripts/truenas/README-appdata-recovery.md
for next-stage procedure (not proof of implementation).


## Native appdata and logical database evidence (November 27, 2026)

Owner verified the pinned logical backup helper and reported successful 214,287-byte Semaphore PostgreSQL archive with catalog validation. An isolated temporary PostgreSQL restore recovered 58 public-schema tables. Full Semaphore application recovery and encryption-key compatibility have not been tested. Keep the matching secrets separately in private recovery storage.

MCP confirmed cron task 2 enabled at 01:00 daily; first scheduled execution remains unverified. Local recursive replication task 1 runs at 04:00 daily from USB_Storage_Space/appdata to Backup/appdata with configured 30-day retention. First manual job 4525 returned SUCCESS at 100%; all four destination datasets, including config and database, reported read-only, and 40 replicated snapshots were visible in the bounded inventory. Existing 02:00 legacy backup and 06:00 backup snapshot tasks remain. No offsite copy, archive expiry, complete media coverage or application-level restore test is established. Do not confuse replicated raw database storage with a tested logical restore.

### RomM recovery (November 28, 2026)
Owner verified physical archive checksums on the independent Backup pool. An isolated copy of MariaDB 13.0.2 had a system-table mismatch from an incomplete 12.2.2 upgrade; mariadb-upgrade completed, all 43 RomM tables passed checks, and a 1.65 MB logical dump restored into a fresh isolated instance. Owner reported SQL backup copied to Backup and compared. Repaired physical data and original accounts migrated to POSIX appdata/romm/database; resources and Redis have dedicated child datasets. Live MCP verified four matching pre-install snapshots and actual runtime mounts. Existing library/assets/config stay on the authoritative legacy dataset, protected by selected file backups. Source VM remains stopped. Recursive appdata snapshots and replication cover new children by configuration; first post-deployment replication remains unverified. Original logical dump restore passed; recurring production dumps and restore tests pending. No offsite protection or automatic archive expiry established.


## November 29 application protection evidence

- Authentik native PostgreSQL 18 logical backup helper (PR #47) installed and owner-reported isolated restore passed. First scheduled 01:45 execution and independent replication coverage require live confirmation.
- RomM MariaDB logical restore passed during migration; 01:30 backup schedule and archive metadata have been observed. Verify latest execution, retention and isolated restore of recurring production archive. Do not convert database engines during consolidation.
- Mealie quiesced SQLite archive and runtime configuration independently transferred and checksum-verified by owner; portable v3.31.0 ZIP exported in an isolated copy and validated. Native PostgreSQL restore passed with 66 recipes, six users and six groups. Retain original archive and stopped source; new PostgreSQL logical backup schedule, isolated restore, media coverage and SSO remain pending.
- Recursive appdata snapshot and local replication configuration does not prove recent replication of every new child dataset. Check live destination snapshots and restore. No full media or offsite backup established. Preserve workstation saves, files and passed-through storage separately before host retirement. Owner no longer requires HomeLab MinIO objects or OpenTofu state; do not infer disposal of Humboldt data or authorization for deletion.

### Home Assistant OS protection gap (November 30, 2026)
Fresh HAOS VM booted on a dedicated zvol on the primary SSD pool; owner confirmed web access. Existing recursive appdata filesystem replication must not be assumed to cover the VM disk. Confirm actual zvol placement, snapshot/replication scope and available capacity. Configure HA-native backups with an independent copy and test recovery before moving to the future NVMe pool or retiring old HA sources. Host-to-guest network path not verified; SMB backup access may need a bridge or other supported route, planned only with local recovery access. No HA backup or restore success established.


## December 7–9, 2026: current protection policy and evidence

This section supersedes earlier hourly appdata guidance. Owner accepted daily recursive appdata snapshots at midnight, retained 14 days, after a total-snapshot-count warning. Legacy data stays hourly for 14 days; appdata local replication stays daily at 04:00 with 30-day destination retention; recursive Backup pool snapshots stay daily at 06:00 for 30 days. Allow existing snapshots to expire normally; do not mass-delete recovery points or assume the warning has cleared. Daily appdata snapshots increase the local recovery point interval to up to 24 hours under successful scheduling. Verify replication and destination retention independently.

Personal SMB dataset: native nonrecursive snapshot schedule daily at 04:30, retained two weeks; the duplicate midnight task was verified disabled December 9. The local replication task created by the wizard is enabled with 30-day destination retention; its initial manual run succeeded at 100%, and the separate Backup/Personal dataset was observed read-only with NFSv4 ACL type. Actual ACL equality, scheduled first run and restore remain unverified. Do not delete existing snapshots. Home Assistant reported a successful scheduled native backup on December 7; destination archive and restore remain unverified. Appdata replication succeeded December 9; neither this nor same-host backup protects against whole-host loss.

Authentik and Mealie daily logical dumps stopped after catalog PostgreSQL image digest changes despite unchanged 18.7 tag. Owner verified stale pins in installed helpers, preserved original scripts, updated only the exact digest to the running reviewed image and manually ran both backups December 7; both returned passed and catalog_validated true, restore_tested false. Verify scheduled execution after repair. Repository helper pins remain to be reconciled; do not re-install an older pin. Extend bounded archive-freshness checks to Authentik and Mealie (current MCP covers Semaphore/RomM only), and design validated version/identity checks that do not silently fail on ordinary image updates. Keep exact service, database major version, mount, private archive and credential protections; do not simply remove identity checks. Add failure notification and safe retention review. No restore of these latest archives, automatic archive expiration or offsite recovery demonstrated.


## December 9, 2026: backup reliability follow-up

PR #65 extended private archive metadata evidence to Semaphore, RomM, Authentik and Mealie; owner deployed and all four reads passed. PR #66 replaced brittle PostgreSQL digest pins in Authentik/Mealie helpers with reviewed PostgreSQL 18.x trixie digest-qualified image identity, exact container/service/mount validation and authenticated server/client major-version checks. Owner installed the reviewed scripts with rollback copies and successful catalog validation. PR #67 sends sanitized failure JSON to stderr, success JSON to stdout and preserves nonzero exit status. Owner installed all four reviewed helpers, verified hashes and failure streams, and ran each successfully; live archive metadata matched all four fresh dumps. No checksum or isolated restore of these latest dumps established.

Native email setup and simulated cron failure delivery were owner-reported successful. All five cron schedules are enabled and configured to hide stdout and expose stderr, verified by MCP: Semaphore 01:00, Mealie 01:15, RomM 01:30, Authentik 01:45, legacy files 02:00. Legacy file backup journal showed seven successful nightly completions Dec 3–9. Owner updated the inline legacy command with an ERR trap that logs and emits the failed stage and preserves the exit code; simulated failure returned stderr and exit 1. Preserve mount checks, original rsync options and no-delete behavior. The stored command and next scheduled runs after these changes, real failure email delivery, and latest restore integrity remain unverified. Do not confuse a successful manual run with scheduled execution.

Owner's read-only snapshot inventory Dec 9 found 13,661 total, almost entirely primary/replicated appdata (99.2%); all appdata snapshots were younger than 14 days. Only five other snapshots exceeded 30 days; ownership/purpose not established. Do not delete them. The existing high count is consistent with recent historical hourly recursive snapshots on both pools; track expiry through the 14-day source and 30-day destination windows, not an assumed exact forecast. Keep retention unchanged. PR #68 added bounded aggregate snapshot monitoring; image published and owner deployed. Action visible after refresh but initial live aggregate query was rejected by TrueNAS; existing paginated snapshot read still works. Fix query compatibility before incorporating the new action into daily monitoring; do not broaden credentials or report failed telemetry as zero. Remaining work: archive retention, verify independent HA backup destination and Personal replication/ACL/restore, isolated current database restores, offsite copies, then NVMe migration planning.

## December 9, 2026: recovery verification and weekly testing

Supersedes the unverified restore and snapshot-monitoring status above. PR #69 fixed aggregate snapshot compatibility; owner deployed and live inventory matched independent ZFS count of 13,661 (6,854 primary, 6,800 Backup, 7 boot). All 13,555 appdata snapshots were younger than 14 days; five other older snapshots remain unidentified. No deletion or retention changes. The read is paginated/non-atomic; used-byte sums are not reclaimable capacity. Health Watch now includes this diagnostic.

PR #70 added owner-installed read-only database retention preview. Candidate policy keeps all points within 90 elapsed days, newest per UTC month for current and preceding eleven months, newest per latest 30 distinct UTC days. Retain all if fewer than 30 distinct daily points or newest older than 36 hours. Dec 9 preview passed for all four apps with 46 archives, zero deletion candidates, all blocked by insufficient distinct daily points. No deletion implementation. Before pruning require independent/offsite coverage, designated known-good points, current preview, and explicit approval.

Owner verified HA automatic backup destination on independent Backup pool: seven daily TAR archives Dec 3–9, latest size matches HA manager, outer archive listing passed for all. Encrypted content, emergency kit availability, isolated HA restore and offsite copies unverified. Preserve backup encryption and recovery key privately. Personal dataset source/replica Dec 8 and 9 snapshot GUIDs matched; Dec 9 checksum dry run found no content or metadata differences across 1,376 objects (~4.37 GB). Follow-up native NFSv4 ACL comparison reported 1,376 checked, zero mismatches/errors. This establishes replica comparison, not SMB client access or actual restore. Personal nonrecursive daily snapshot moved to 04:30 Pacific, two-week source retention; duplicate midnight task disabled, automatic local replication enabled with 30-day target retention. First new scheduled execution due Dec 10; verify independently.

PR #71 merged and owner installed database_restore_verify.py. All four latest Dec 9 logical archives restored successfully in isolated disposable databases: Semaphore PostgreSQL 16.16, RomM MariaDB 13.0.2, Authentik and Mealie PostgreSQL 18.7. Aggregate 415 tables and 374,241 rows counted; archive hashes unchanged during tests. No original grants/ownership, semantic comparison against live DB, application startup or whole-host recovery tested. Mealie initially blocked by host memory preflight, then passed unchanged. Keep no-network, no-production-bind, cached image and cleanup guards; fixed profiles need review after DB image updates. Retain 4 GiB available-memory preflight, 3 GiB container cap and sequential execution.

PR #72 added weekly wrapper; #73 extended it with bounded private metadata markers. Owner installed pinned reviewed versions and manually verified all four, including successful automatic memory retry on final run. Latest attempt and last-success reports stored separately; markers encode fixed state/check time/archive time and match JSON report mtime. Do not equate metadata with independent execution or contents. Native cron ID 6 enabled Sunday 07:00 Pacific, stdout hidden/stderr visible, live verified; first scheduled run due Dec 13. Manual success does not prove unattended execution or email delivery. Health Watch checks archive freshness and restore evidence separately, overdue attempt after Sunday 10:00 and success age >8 days. No automatic restore invocation or pruning via MCP.

Remaining priorities: verify next nightly Personal replication and actual copy-out restore, Sunday scheduled restore and failure notification, HA emergency kit and restore, encrypted offsite recovery copies for critical files/DBs/HA/configuration, then NVMe mirror migration planning. Retention pruning remains deferred. Do not upgrade ZFS feature flags or retire recovery sources prematurely.

## December 10, 2026: TrueNAS 27 and hardware update

Owner upgraded to 27.0.0 Early Adopter. Existing primary RAIDZ1 and independent Backup pools reported ONLINE after a USB backup disconnect/reconnect and graceful reboot. Residual volume/SMB alerts and post-reboot backup/SMB functionality require follow-up; healthy pool state alone is insufficient. Two new Samsung 980 PRO 2 TB NVMe drives are detected; boot NVMe is separate. Device enumeration changed on reboot: identify by serial privately and verify boot membership before any storage operation. Do not create the mirror or migrate datasets until SMART, backup/restore and capacity gates pass. Planned separate mirror provides about 2 TB nominal (1.82 TiB before overhead). Keep media on SATA; consider application/database datasets on mirror. Native ix-apps migration does not automatically migrate external host paths, HA zvol or backup helper paths. No new mirror created. Preserve old boot environment; do not upgrade ZFS features merely to clear a notice.

Live snapshot summary on Dec 10 showed 13,722 total (13,621 appdata primary/replica); historical hourly snapshots dominate after daily schedule change. Let retention expire naturally; no deletion authorized. Do not infer boot snapshots were deleted merely because the new API did not list them. Personal task now daily 04:30, nonrecursive, 14-day source and 30-day replica retention; first new scheduled replication succeeded before OS upgrade. Prior matched-snapshot checksum and ACL comparisons passed; actual copy-out restore remains pending. Four database archive freshness checks passed on Dec 10 before upgrade; Sunday Dec 13 first scheduled restore and next post-27 backups remain unverified. HA daily backup reported successful; independent copy and actual recovery not reverified. Offsite copies and archive pruning remain deferred.


## December 13, 2026: post-upgrade recovery evidence

Live MCP at approximately 12:01 PST confirmed all three pools ONLINE, including the deployed two-drive NVMe mirror; no scheduled protection references NVMe. S3 running/enabled is not proof of bucket access or coverage. Preserve existing protected storage until a reviewed migration and recovery plan passes. Daily appdata and Personal snapshot/replication jobs reported SUCCESS/current (Dec 13 replication jobs 9826 and 9903), with existing 14-day source and 30-day replica retention. Legacy hourly snapshot current at noon; daily Backup snapshot at 06:00. Legacy file-copy completion, HA destination copies, independent restores and offsite coverage not independently verified.

Daily archive evidence (Dec 13 PST, all METADATA_VERIFIED): Semaphore 01:00:01, 218935 bytes, 18 archives; Mealie 01:15:02, 352601 bytes, 11 archives; RomM 01:30:02, 19839717 bytes, 19 archives; Authentik 01:45:03, 14357779 bytes, 15 archives. All newer than expected daily run, ages approximately 10–11 hours. No checksum, catalog or restore proof from metadata; timestamps corroborate, not prove, scheduled execution.

First Sunday restore cycle: cron ID 6 enabled Sunday 07:00 local, stdout suppressed/stderr exposed. All four latest attempt markers are MEMORY_PREFLIGHT_BLOCKED (no tested archive timestamp): Semaphore Dec 13 07:04:02 PST; RomM 07:08:02; Authentik 07:12:02; Mealie 07:16:03. Last-success markers remain RESTORE_VERIFIED from Dec 9 15:07:58, 15:08:12, 15:08:47 and 15:09:59 PST respectively (about 93 hours old at observation); tested archives Dec 9 13:10:33–36 PST. All marker metadata verified, no independent report-content or restore execution check. Visible cron job 10284 FAILED, but timestamps and script identity not exposed; likely related, not proven. Six-hour available memory minimum approximately 2.93 GiB, mean 3.76 GiB and latest 3.89 GiB; supports the reported preflight block without establishing general host memory pressure. The guard prevented tests, not a database corruption finding. Investigate a safe resource/scheduling plan; do not lower the 4 GiB guard, change the 3 GiB cap, stop production apps or rerun without explicit owner authorization. Alert on blocked outcome even while last success is within eight days; verify a new successful result when resolved.

Snapshot aggregate at 2026-12-13T20:01:25Z: complete 13901 expected/observed, matching counts before/after. Primary 6960, Backup 6941; boot not exposed, NVMe not represented in snapshot inventory. Primary appdata 6894 (645 aged 14–30d), replica appdata 6882 (644 aged 14–30d), combined 13776 (+221 from Dec 9 baseline 13555, +37 from Dec 12). All snapshots: 12597 under 14d, 1299 aged 14–30d, 5 at least 30d, zero unknown ages/used fields. SnapshotTotalCount WARNING dismissed. Primary net growth slowing but older historical hourly source snapshots persist; check expiration behavior after scheduled cleanup, do not presume policy enforcement. Investigate if older source counts persist or grow beyond reasonable cleanup opportunities. Replica retains 30 days. Non-atomic pagination and individual used-byte sums are not reclaimable capacity. No snapshot deletion or retention change authorized.
