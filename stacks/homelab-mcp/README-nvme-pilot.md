# NVMe appdata migration — qBittorrent pilot

This is a one-app, default-disabled candidate for TrueNAS 27.0.0 / catalog
qBittorrent 1.4.25. It is not a fresh install, upgrade, arbitrary app edit,
or generic replication interface. No data is deleted. Bulk downloads remain
on the original SATA dataset. The old config dataset remains intact.

## Before enabling

- Review CI and source; verify the installed version and private configuration,
  export the current TrueNAS config with secret seed to private independent
  storage and confirm recoverable qBittorrent data. Verify other clients,
  scheduled tasks and shares are not writing either config dataset. Keep a
  local TrueNAS management session; do not start/edit the app or touch either
  dataset during the operation.
- Keep existing SATA appdata snapshot and Backup/appdata replication intact.
  Create a separate daily recursive snapshot task on NVMe/appdata (14 days)
  and a daily local recursive replication task to the distinct
  Backup/NVMe-appdata destination (30 days), with no destructive overwrite.
  Do not repoint the historical replication task or prune its snapshots.
- Require an existing mounted NVMe/appdata parent and an absent destination
  child (including an absent directory at that path). Do not create the
  qBittorrent child manually.
- Deploy the reviewed MCP image manually, never through its own active
  tunnel; retain the original image and private env. Refresh actions. Run
  read-only preflight first; an unsupported API response is a blocker, not
  justification to weaken checks. TrueNAS 27 returned GUIDs and the standard written property in owner-side
  read-only tests, but omitted written@snapshot. The pilot uses a bounded
  inventory and numeric createtxg to verify the same latest snapshot before
  and after reading written. Missing, ambiguous or over-limit inventory,
  changed snapshot identity or nonzero written blocks cutover. This measures
  referenced-space changes, not an atomic file-content comparison; pending
  transaction accounting and concurrent changes remain possible. Keep all
  other writers and snapshot changes excluded throughout the cutover.
- Only when reviewed, set TRUENAS_NVME_QBITTORRENT_ENABLED=true in private
  runtime environment and retain the existing separate admin credential.
  Existing TRUENAS_ADMIN_APPS and TRUENAS_ADMIN_SNAPSHOT_DATASETS must
  explicitly include qbittorrent and USB_Storage_Space/appdata/qbittorrent.
  Admin API needs APPS_WRITE, snapshot creation and REPLICATION_TASK_WRITE
  as well as scoped job visibility. Do not grant unrestricted shell, generic
  RPC, root SSH or wildcard targets. Keep the flag off until tested.

## Fixed stages

1. truenas_nvme_preflight: no writes. Review each check. Existing source
   replication task must report a successful job, not proof of restoration.
   Verify recent independent backup and available capacity separately.
2. truenas_nvme_step("stop", "nvme:qbittorrent:stop", recovery_reviewed=true)
   creates a private durable receipt, records config fingerprints and submits
   a graceful stop job. Do not proceed until truenas_nvme_status and the
   local UI confirm SUCCESS and STOPPED.
3. truenas_nvme_step("copy", "nvme:qbittorrent:copy") creates an exact
   nonrecursive snapshot and submits a one-time local ZFS replication to
   a new child with no overwrite, forced resync, deletion or retention
   pruning. Inspect status and UI until verified SUCCESS.
4. truenas_nvme_step("switch", "nvme:qbittorrent:switch") checks matching
   snapshot GUID matching the recorded source GUID, latest snapshot identity,
   zero reported written bytes on both datasets,
   standard mountpoints, root ownership, mode and ACL properties, unchanged
   private catalog configuration and backup task coverage. Updates only the
   config host path within the original values. TrueNAS may start the app
   as a consequence of the update. No image or network change intended.
5. When switch job is verified, if the app remains stopped, use
   truenas_nvme_step("start", "nvme:qbittorrent:start"). Verify runtime
   mounts, existing qBittorrent sessions, WebUI and a representative
   permitted download path. Verify the first new independent replica job
   and its snapshot GUID and restore a sample separately. Disable the opt-in.

Status never returns raw config, job arguments, exception payloads or
credentials. The original dataset is retained; do not assume restarting
against it after destination writes is a safe rollback. If any step is
ambiguous or fails, inspect the local UI and both datasets before deciding
whether to restart with the original config or reconcile later writes.
Never replay a submission or clear its private receipt merely to retry.
No automatic rollback or cleanup. Recovery requires separate owner review.

The remaining seven external app migrations require separately reviewed
profiles, database-consistent archives and recovery evidence, custom Compose
and env_file path changes where applicable, and updates to fixed backup
helper checks and schedules. Leave management apps and HA zvol untouched
until independent recovery access is verified.

API contracts: https://api.truenas.com/v27.0/api_methods_replication.run_onetime.html
and https://api.truenas.com/v27.0/api_methods_app.update.html .
