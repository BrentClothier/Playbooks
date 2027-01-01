# Automation and Control Boundaries

## HomeLab MCP

The HomeLab MCP service is the bridge between ChatGPT and local infrastructure.

Security intent:

- no arbitrary shell execution;
- no generic SSH execution;
- no Docker socket exposed directly to MCP;
- credentials stay in local environment/secrets;
- common credential material is redacted from MCP responses and logs;
- integrations should expose narrow operations rather than generic administrator APIs.

## Proxmox

MCP access is read-only. A dedicated API token is granted audit/visibility permissions rather than general administration.

Provisioning and configuration changes should go through infrastructure-as-code and Semaphore whenever practical.

### Migration diagnostic actions

The MCP provides bounded read-only Proxmox API views for guest disk/configuration metadata (`proxmox_guest_config`), recent migration tasks (`proxmox_migration_status`), backup job definitions and task results (`proxmox_backup_status`), redacted task output (`proxmox_task_log`), Proxmox-visible ZFS pool summaries (`proxmox_zfs_pools`), and Proxmox-visible storage volume listings (`proxmox_storage_content`). These do not offer arbitrary commands, pool export/import, migration initiation, snapshots, or backup creation. They cannot replace `zpool status -v`, a recursive `zfs list`, guest filesystem inspection, or restore tests.

Require node/guest/task path validation, finite result limits, selected config fields, and redacted log text. Confirm errors and the destination storage independently after any migration. For any new permissions, grant the minimum appropriate Proxmox Audit read access; do not broaden write privileges.

## Semaphore

Current direction: fresh official Semaphore image with PostgreSQL on TrueNAS, Git-backed Compose, dedicated persistent datasets, private credentials, consistent database backup. Recreate needed templates; preserve old management access until tested. The owner does not require old database migration unless an actual dependency warrants it.

Semaphore is the preferred state-changing automation layer.

Current projects:

- `Clothier HomeLab`
- `Clothier Homelab IaC`

MCP may run existing templates but does not accept arbitrary playbooks, shell commands, branches, tags, inventory overrides, or free-form arguments.

### Replacement plan during TrueNAS consolidation (owner intent, November 22, 2026)

The owner prefers a fresh, current Semaphore deployment over continuing the
existing version-constrained installation built around a particular OpenTofu
toolchain. Keep Semaphore as an option for approved repeatable tasks, especially
Humboldt ETL; do not assume that a pre-existing OpenTofu version is required
once the Proxmox VM workflow is retired. Verify tooling/runner versions before
replacing any still-needed OpenTofu automation.

Live inspection found three projects: `Clothier HomeLab`,
`Clothier Homelab IaC`, and `Humboldt Government Intelligence`. The latter two
had no task templates; legacy HomeLab tasks and Humboldt automation live in the
first project. Existing template IDs, schedules, inventories, variable groups,
credentials, SSH keys, and database history are not automatically reconstructed
from the Git-tracked Ansible and OpenTofu source. Export needed project
configuration and make a consistent backup of the Semaphore MySQL database
and application encryption settings **privately** before a clean reinstall.
Check new project/template IDs and refresh the MCP's authorized template scope
and credentials after migration. Never publish exports or secrets to GitHub.

Current installed container metadata identified upstream Semaphore 2.18.10
despite a floating image tag at the observation time; no proof of the specific
custom OpenTofu build is available from the metadata alone. Pin tested versions
and preserve the old service until new task execution and connection tests pass.
Do not have the HomeLab MCP redeploy itself.

### Template allowlist semantics

The historical MCP setup intentionally used
`SEMAPHORE_ALLOWED_TEMPLATES=*`. In the current source, `*` means any template
visible to the configured Semaphore API token, including templates created
later. A narrower configuration uses explicit `project_id:template_id` pairs.

This setting changes which existing templates MCP may start; it does not widen
the MCP input surface. The run tool still does not accept arbitrary playbooks,
shell commands, branches, tags, inventory or survey overrides, limits, or extra
arguments. The currently deployed allowlist value is runtime configuration and
must be checked through safe configuration metadata rather than inferred from
this historical record. Do not expose the raw environment or credential values.

### Important OpenTofu rule

Do **not** use the generic root OpenTofu Apply path for the Humboldt project.

A prior plan showed unrelated drift against existing VMs. Humboldt therefore has its own isolated OpenTofu root and state under:

`opentofu/humboldt/`

The general rule is: new projects with materially independent lifecycle should get isolated state rather than being appended casually to the original root configuration.

The HomeLab MCP/control-plane work and the Humboldt public-data application are
separate projects even when they use the same MCP transport and Semaphore
service. Shared transport does not merge their permissions, deployment
lifecycle, or IaC state; Humboldt remains isolated under `opentofu/humboldt/`.

## Portainer

Allowed use cases include:

- read environment/container/stack state;
- inspect redacted logs;
- start/stop/restart selected containers;
- guarded redeploy of eligible Git-backed stacks.

### Git redeploy safety

The MCP Portainer redeploy path:

- is restricted to tested Portainer 2.45.x behavior;
- verifies the stack is Git-backed;
- validates environment metadata before the write;
- omits Env from the Git-redeploy payload so Portainer preserves existing values;
- verifies Git identity and environment-variable metadata after the API call;
- refuses to self-redeploy `homelab-mcp`;
- permits retry from Error state only when the latest deployment record is also an Error.

A real test against `family-archive` on Portainer 2.45.1 completed successfully with all 18 environment variables and Git metadata preserved.

## UniFi

MCP is intended for:

- device/client visibility;
- health/statistics;
- retained CEF/syslog events;
- WAN, Wi-Fi, and security troubleshooting.

It is not intended to expose unrestricted network configuration.

### UniFi Protect sensor integration

The HomeLab MCP also exposes two narrowly scoped read-only UniFi Protect
sensor actions:

- `unifi_protect_sensors` — current sensor inventory and selected contact,
  motion, environmental, connectivity, and battery data (bounded output).
- `unifi_protect_sensor` — selected live telemetry for one validated sensor ID.

These use the official local Protect Integration API on the UniFi console.
Runtime credentials (`UNIFI_PROTECT_URL`, `UNIFI_PROTECT_API_KEY`,
`UNIFI_PROTECT_VERIFY_SSL`) are optional overrides; when they are absent,
the deployed server reuses the existing UniFi Network URL, API key, and TLS
verification settings. Protect permission must still be confirmed by a real
sensor request, not inferred from Network API success.

Both MCP actions allow GET requests only to Protect sensor endpoints. They
do not expose camera footage, snapshots, audio, Protect configuration, alarm
controls, or a generic API proxy. Avoid logging API keys and never record
private sensor identifiers, locations, event histories, or personal room
names in this public KB.

A successful Protect sensor status query proves API connectivity and the
reported sensor telemetry only. A smoke/CO listener appearing connected does
not independently prove its alarm-detection or notification chain works.
Verify alarm functionality through the vendor's supported testing procedure.

### Additional read-only Proxmox preflight diagnostics

For hardware and ZFS migration, narrowly scoped read-only API actions
`proxmox_cluster_quorum`, `proxmox_zfs_pool_detail`,
`proxmox_physical_disks`, and `proxmox_disk_smart_health` are implemented
in the MCP source. Availability requires deployment and a refreshed ChatGPT
action snapshot. No export, import, wipe, reformat, SMART-test initiation,
ZFS modification, node shutdown or cluster-member removal is exposed.

Use these before changing hardware to check cluster quorum, disk identity,
pool vdev state and scrub descriptions. They cannot replace LXC-rootfs
permissions, NFS export inventory, ZFS dataset/snapshot listings, independent
backups or verified restore testing. Keep private disk serials in a secured
migration record, not this public repository.

## TrueNAS integration

TrueNAS is the primary target platform for storage and applications. The first
13 read-only actions were verified against the deployed TrueNAS 25.10.7 system
on November 26, 2026. Stage-one diagnostics extend that backend with:

- `truenas_disk_temperatures`: current disk readings, null means unknown;
  this is not SMART attributes, endurance or a health certification.
- `truenas_backup_status`: periodic snapshot, replication, cloud sync,
  cloud backup and rsync task definitions, schedules and reported state.
  An unavailable group is explicitly unknown; a configured task is not proof
  of completion, independent retention or a tested restore.
- `truenas_scrub_status`: schedules and reported pool scan state.
- `truenas_performance`: bounded 1–24 hour reporting aggregates and latest
  sample for approved system and inventoried-device metrics.
- `truenas_importable_pools`: bounded read-only discovery scan; never imports
  a pool. Use only on demand rather than each scheduled health check.
- `truenas_system_updates`: update status and offered version; no download,
  installation or restart.
- `truenas_ups_status`: service state and supported reporting graphs when
  the UPS service is running; unavailable telemetry is not healthy status.
- `truenas_vm_status`: runtime state, not VM resource consumption.
- `truenas_nfs_client_count`: reported connected client count, not proof
  of functional mounts.

Treat stage-one code, published image, deployed revision, refreshed ChatGPT
action set and successful live calls as separate milestones. Verify actual
availability before relying on any new tool. Full SMART/endurance, raw
application logs, app statistics streaming, arbitrary filesystem ACL reads and
free-text alert details are not included in this release; do not invent them
or substitute shell access. Alert class and severity remain available through
the existing alert metadata tool.

Use fixed read RPCs over verified TLS WebSockets. Runtime username must match
the API key owner. Prefer a dedicated least-privilege read account, not a full
administrator key. No generic API proxy, shell, storage mutations, implicit
imports or app lifecycle changes are authorized by these diagnostics.

### Scheduled health watch

Use the current KB and live API evidence to distinguish expected service
availability from actual status. For automated six-hour checks, notify only
on meaningful new or worsening exceptions, material monitoring failures, or
resolved incidents. Consolidate nonurgent warnings, suppress duplicates and
expected maintenance, and omit routine healthy reports. Prefer native
immediate alerts for critical hardware faults; a scheduled model check is
not a substitute. Keep scheduled checks strictly read-only. Do not claim that
an empty list or missing telemetry establishes health. During migration do
not alarm on deliberately offline services or disks until they are expected
online. Never publish private device identifiers, credentials or live logs.


## Future Codex execution

A ChatGPT/Codex access token is available for future automation.

Preferred pattern:

```text
ChatGPT -> Semaphore -> isolated Codex job -> Git branch/PR -> tests -> approved deployment
```

Codex should not receive an unrestricted HomeLab administrator role. Give each job only the repo, credentials, and systems required for that task.

Good candidates:

- MCP development and tests;
- Ansible playbook maintenance;
- Compose updates;
- collector/ETL development;
- linting and infrastructure validation;
- pull-request creation.

Secrets must remain in Semaphore or another secret store and must not be committed to Git or returned through MCP output.


### Stage 2 diagnostics (deployed and verified November 27, 2026)

The first expansion adds cron schedule metadata (no command or description),
session-visible cron middleware job history (not the host journal), exact
inventoried ZFS dataset-root stat metadata (no arbitrary paths or file
contents), and installed application container inventory (no console access).
Historical reporting accepts either dictionary samples or legend-aligned
array samples, otherwise reports unknown. PR #20 passed CI and was merged. Image publication, deployment and action refresh are separate gates. The four new actions remain
read-only and require the deployed API version and corresponding read roles.
The cron history endpoint cannot prove an ordinary scheduled cron run.

The owner has requested additional controlled administrative and shell
execution capabilities. Implement these separately: fixed-purpose native API
operations with explicit target validation and write enablement, and approved
Semaphore templates or narrowly scoped scripts for host diagnostics, backup
verification and restoration. No generic root shell, arbitrary RPC proxy,
Docker socket, credential disclosure, or self-redeployment. Keep actual
authorization and allowlists enforced by the backend. Destructive operations
remain outside automatic execution. Preserve an independent recovery path.
Raw database files are not a substitute for consistent logical backups.

Current migration evidence (owner report, November 27): selected personal
files, audiobooks and application files passed checksum comparison; the
nightly file backup reported successful completion at 02:00; primary hourly
and backup daily snapshot tasks reported successful runs. The sample restore,
database backups, full media coverage and offsite protection remain
unverified or out of scope. These are dated observations, not ongoing state.
The new application datasets require their own snapshot and backup coverage.

Deployment requires CI, merge, image publication, manual redeploy outside the
active MCP tunnel, action refresh and live validation. Update bundled and
standalone skills only after reconciling the actual deployed capabilities.

### Stages 3 and 4 (merged and published November 27, 2026)

PRs #21 and #22 passed CI, merged, and were included in the published MCP image
`ghcr.io/brentclothier/homelab-mcp:b19fbe51d6ab9742f3eb1635da359636b03abba8`.
The owner redeployed and refreshed Action control November 27; all 32 TrueNAS actions were visible. Catalog reads, directory metadata and ACL reads succeeded; the scoped write credential successfully created the appdata and Semaphore parent datasets. Further writes stopped after temporary authentication failures. Stage 3 adds catalog reads, explicitly allowlisted dataset creation,
nonrecursive snapshots and start/stop of non-management applications. Writes
are disabled by default and require a separate administration credential,
exact configured targets and target-specific confirmation. Confirmation binds
intent to the target but is not independent human authorization. Configure the
least privileged account supported by TrueNAS. Stage 4 adds bounded directory
metadata and ACL reads for explicitly permitted dataset roots, and sorts cron
job history. No arbitrary file contents or host shell are exposed.

Configuration keys: TRUENAS_ADMIN_ENABLED, TRUENAS_ADMIN_USERNAME,
TRUENAS_ADMIN_API_KEY, TRUENAS_ADMIN_DATASETS,
TRUENAS_ADMIN_SNAPSHOT_DATASETS, TRUENAS_ADMIN_APPS and
TRUENAS_DIAGNOSTIC_DATASETS. Keep credentials out of Git and model output.
See stacks/homelab-mcp/.env.example and README-admin.md for configuration.

The fixed-purpose scripts/truenas/backup_ops.py helper has passed CI but is
not installed on the host or wired to an approved execution template. No
live restore has been performed. Install and approve the exact command and
private configuration separately; never expose a general-purpose shell.
Custom Compose deployment, application installation, backup runner wiring
and consistent database backup remain future work. The existing MCP tunnel
must not redeploy itself.

### Persistent connection reliability (November 27, 2026)

PR #23 passed CI and merged at ee56191889b659d2e5ae80399c2fad0b65e8b4a8. Separate persistent read/admin sessions serialize requests, pace new logins and respect a ten-minute authentication cooldown on failure. No automatic RPC replay. Keep verified TLS, backend target scopes and independent administration credentials. Temporary authentication failure recovered without key changes; rate limiting is the leading explanation, not a confirmed server-side diagnosis. Image was published and the owner manually redeployed November 27. Portainer reported the recreated MCP container running and healthy; a batch of ten TrueNAS read-only actions (including multi-RPC backup and mount checks) completed successfully in 8.3 seconds with no authentication failures. Long-term reliability and exact running image revision are not independently established. Action schemas and environment variables are unchanged. Before resuming writes verify live inventory and preserve existing datasets. Subsequent authorized live operations successfully created and verified both Semaphore child datasets (config and database) and the nonrecursive parent snapshot pre-deployment-2026-11-27. Recurring recursive snapshot coverage, independent appdata backup, consistent database backups and the legacy sample restore remain pending. Do not confuse a parent-only snapshot with child protection.

### Git-backed application deployment (November 27, 2026)

Semaphore Compose is merged on main via PR #24, pinned to f6bb37ba1eda27d2fa700bfabcd4ddc52e61f32a. PR #25 passed both CI workflows and merged at 1286a91ea5f64cf3bb43ba52a30d7b5dc4fd5797. It adds a default-disabled create-only Semaphore action, fixed Git source/blob verification, private runtime secrets, mounted/empty dataset and recursive snapshot preflight, a persistent attempt fence, and bounded deployment status. No arbitrary YAML, app updates, full drift comparison or deletion. Image publication, manual redeployment, action refresh, private runtime configuration and live app creation remain distinct gates. The owner created the hourly recursive appdata snapshot task, retention 14 days, verified enabled; initial run was pending at inspection. See stacks/homelab-mcp/README-admin.md and stacks/semaphore-truenas/README.md. Do not retire the old Semaphore until replacement login, representative safe task, backup/restore and MCP access are verified.

On November 27 the owner configured private deployment settings, redeployed and refreshed actions. The fixed Git-backed Semaphore creation passed preflight and TrueNAS job 3262 returned SUCCESS. The native custom app reported RUNNING, with both Semaphore v2.20.23 and PostgreSQL 16.16-trixie containers running and matching expected image tags. This verifies initial deployment, not functional login, full Compose equivalence, database backup/restore or migration of old automation. The old control plane remains unchanged. Configure trusted HTTPS, test login and create a dedicated API token privately before reconnecting MCP; retain existing access until the new automation path is validated.


### Native Semaphore bootstrap and restricted runner (November 27, 2026)

PR #26 passed all validation and published the image from merge
b06e0a66c80f6ae0b41abe11f02ec988df1e6725. Owner deployed and refreshed actions.
Bootstrap created the native HomeLab project, public Git repository, no-auth
key, empty variable group and smoke template; repeat invocation reused all
five resources. After disabling bootstrap and authorizing the exact template,
task 1 succeeded and emitted HOMELAB_SEMAPHORE_RUNNER_OK from the reviewed
merge revision. This verifies Git checkout, API execution and log retrieval,
not host execution or backup recovery.

Owner selected Tailscale Serve as the preferred private HTTPS access layer,
and intends to retain Authentik for centralized identity/SSO when sharing
selected services. Keep administrators separate from shared service users;
verify restrictive network grants and app access policies before sharing.
Do not retire existing proxies or identity services until dependencies are
audited. Native Semaphore HTTPS and MCP connectivity were verified; the
management VM required its own Tailscale client.

Next increment proposes native project:* scope with live name and fixed-task
settings checks, and create-only backup templates. See
scripts/truenas/README-backup-runner.md for the owner-controlled restricted
SSH keys, exact sudo commands, private variable groups, pinned host identity
and negative tests. No generic shell or root login. The scope is not a
sandbox for arbitrary Git code: trust only reviewed project templates and
restrict editors. Live runner installation, restore, independent appdata
backup and database protection remain unverified.


### Restricted backup runner: live verification (November 27, 2026)

PR #27 merged at 4044e87243d389db43710ed40b216a463e724752. The owner
installed the reviewed root-owned helper and private config, two separate
forced-command SSH keys and exact sudo rules, then deployed the dedicated
project scope (1:*) and disabled bootstrap. Template preparation created
verify template 2 and restore template 3 in project 1. Task 2 completed at
14:53 PST: a 53,805-byte temporary restored sample matched the backup and
current source. Task 3 failed preflight/execution; root cause not confirmed.
Retry task 4 succeeded at 15:25 PST after 17m13s: both legacy backup groups
returned rsync exit 0 and zero regular files needing transfer. The MCP
read back the task status and sanitized results independently. No source
or backup data was modified. These are dated observations, not guarantees
of future execution or complete recovery.

Owner-reported local sudo and forced-command restore tests succeeded. SSH
forwarding and PTY denial, effective password policy and unrelated sudo
negative tests still need explicit evidence; do not claim full security
validation. Do not widen the existing SSH or sudo scope. Git main and
project editors are trusted; the project wildcard is not a sandbox.

Next: native independent appdata replication with private destination,
consistent Semaphore PostgreSQL dump and isolated restore test, recovery
of the matching encryption/configuration secrets, then Git-backed app
update and migration. Do not retire old management infrastructure yet.


### Native application protection and migration preflight (November 27, 2026)

PR #28 merged at 4211bf9dcd718d158f3065307218b5c308569c87. Owner installed the pinned PostgreSQL backup helper after verifying Git blob identity. Owner-reported first logical archive was 214,287 bytes with catalog validation successful; isolated PostgreSQL 16 restore passed and recovered 58 public-schema tables. This does not test Semaphore login, stored credential decryption, or full application recovery. MCP verified the daily 01:00 cron configuration and local recursive appdata replication at 04:00, retention 30 days. Initial replication job 4525 succeeded; all four expected destination datasets were read-only. First scheduled database backup remains unverified. No automatic logical archive expiry yet.

Owner-reported SSH negative tests: forwarding explicitly administratively prohibited (exit 255), PTY allocation denied, and unrelated sudo policy lookups for Bash, Python and id each denied (exit 1). Together with earlier forced-command restore and both successful native tasks, these establish the tested restrictions. Effective password and keyboard-interactive policy remains unverified. Do not widen host execution permissions.

The legacy Plex stack is recorded in Portainer, but its Servarr environment is offline and Proxmox reports the source guest stopped. API inspection returned 502 and no volumes were listed by the configured Proxmox storage content endpoint. This does not prove the source volume is destroyed. Preserve the stopped guest, investigate its backing storage and backup inventory before starting it, and locate the original Plex config and database before creating a replacement. Native media directories are on the authoritative imported pool; do not relocate or delete the underlying dataset. No Plex create/update authorization or image/path guess has been added. New read-only app host resources and fixed Plex destination preflight actions require tested MCP deployment and action refresh; the preflight cannot authorize deployment or establish source recovery. Reusable pinned Compose loading keeps immutable revision and blob checks; all actual create/update definitions must be reviewed individually.

### Catalog-first application management (November 27, 2026)

Owner chose native catalog first where compatible, custom Git-backed Compose for workloads needing it. Native local ZFS host paths for app configuration and data, not NFS; retain legacy paths within migrated containers. Tailscale catalog and Semaphore custom app remain valid. Plex source recovered from stopped Servarr LXC; owner verified private archive checksum, archive extraction comparison and both Plex database integrity checks using the exact original image. Native Stable Plex 1.3.28 is RUNNING, original upstream version and image digest matched live; owner reported reaching the server by LAN IP. Playback, metadata, hardware transcode, actual runtime mounts and ongoing replication still need verification. Keep original LXC and independent archive. Unmerged custom Plex Compose candidate PR #30 is superseded, not deployed.

Owner removed the Arr stack and deferred reinstallation; retain qBittorrent as next desired app. Do not reinstall other Arr apps absent request. New fixed fresh qBittorrent catalog creation is default-disabled; existing config migration is a separate path. Runtime mount read and exact catalog upgrade preview are not proofs of successful upgrades. See README-admin.md for gates and scope. No automatic updates/deletes or changes to management apps.

Catalog qBittorrent fresh-install attempt: owner prepared the empty config/download directories; initial preflight passed but TrueNAS rejected the requested specific IP for both host port bindings. The interface was DHCP-configured. The new preflight checks the live catalog IP choices as well as interface inventory; no wildcard fallback, network changes or automatic retry. Existing app inventory remained unchanged. Defer until a supported private bind address and owner-reviewed attempt reset are available.

### Network management inspection

Owner requested more UniFi management capabilities after qBittorrent's catalog bind failure. Native DHCP reservations do not make an interface statically configured in TrueNAS. Review of the public UniFi Network v11.0.97 official API specification (near the installed version) identified network/DHCP configuration, DNS and firewall policy reads, but not reservation CRUD or port-forward inventory. New bounded official API read tools inspect these settings and connected-client address observations, plus TrueNAS reported gateways, DNS, routes and catalog IP choices. No new key or additional permissions needed for source changes; live access still must be verified. Do not infer a free address from absent connected-client records. No legacy API writes or automatic network changes; use owner-controlled local console and rollback plan for any static IP transition. A reservation or safe exclusion needs separate confirmation in UniFi before disabling DHCP.


### Reviewed catalog profiles (proposed)

Owner requests MCP-driven native Audiobookshelf migration and reusable catalog management. Recovered source was 2.37.2; owner verified archive transfer checksum and SQLite integrity using pinned 2.38.0 image, and live inventory confirmed four matching pre-install snapshots. Preserve original mount paths and read-only audiobook library. New profile interface lists reviewed profiles, reads preflight and submits a backend-enabled exact catalog create; qBittorrent gate retained. No arbitrary app values or RPC, no upgrade/delete, no generic shell. Owner-side archive checksum, source version and SQLite check remain separate evidence from metadata preflight. Deployment and live validation pending. See README-admin.md for configuration and attempt fence.

### Native RomM migration (November 28, 2026)
PR #35 merged at dfa2c0d26b5d700ee161a3c3193df88fecb1a70a. CI and production build succeeded; owner redeployed MCP and refreshed actions. Fixed custom RomM preflight passed all 12 checks and the guarded create returned a job identifier; subsequent live application and mount inventory confirmed RUNNING RomM 5.4.1 and MariaDB 13.0.2 at the expected image digests, with all six intended bind mounts. Job terminal state was not independently captured. Original source VM verified stopped. Owner reported application looks good and Tailscale access configured. Private raw env files reside on NAS, not in MCP or Git. Create is disabled by default and has a persistent no-replay fence; disable the opt-in after migration. No generic deployment, update, or shell capability. Keep source and recovery archives. See stacks/romm-truenas/README.md. Nightly logical backup helper proposed separately; schedule and execution need owner verification.

### Native Authentik and restricted MCP access (November 28, 2026)

Native catalog Authentik 2026.8.7 (package 1.3.74), PostgreSQL 18.7, server and worker running with expected mounts; old custom deployment stopped. Owner reported existing login working, successful installation of updated logical backup helper, and isolated production backup restore test passed. First scheduled 01:45 backup, provider-specific sign-ins, configuration recovery and independent replication coverage still require verification. Retain old app stopped for at least seven days and until recovery gates pass; no data deletion without separate authorization.

The proposed optional Authentik read integration exposes only paginated application, generic provider, group and flow metadata. No user records, tokens, client secrets, keys, expressions, flow exports, membership changes, generic API or write methods. Use a dedicated service account with a dedicated role granting only view permissions for applications, providers (including concrete types if necessary), groups and flows. Prefer object-scoped grants where practical; do not grant superuser, administrator role, change/add/delete, token-key access or access to sensitive credentials. Authentik permissions are enforced by Authentik; MCP projections are not a substitute. Verify each read separately and check denied permissions using the owner's local admin interface. An empty list may indicate permission filtering.

Set AUTHENTIK_URL to the private verified HTTPS origin and AUTHENTIK_API_TOKEN to the dedicated API token in the private Portainer stack environment and service mapping. Do not share token values with the model or commit them. The server makes fixed GET requests, does not follow redirects or use ambient proxies, requires verified TLS and returns only bounded selected scalar metadata. No HTTP or certificate-verification fallback. Owner manually deploys the tested image and refreshes the ChatGPT action set, then verifies all four read calls. Do not self-redeploy the active tunnel. Keep future write actions separately reviewed and explicitly scoped, with distinct credentials; never delegate administrator, group privilege escalation, MFA or global authentication-flow modifications automatically.


### Mealie migration (November 29, 2026)
Owner recovered the quiesced SQLite volume and private runtime configuration,
verified the encrypted transfer and inner checksums on independent Backup,
and reported SQLite integrity success. An isolated Mealie v3.31.0 rehearsal
successfully exported a portable ZIP with matching recipe/user/group counts.
Owner staged a verified copy on dedicated POSIX data and PostgreSQL datasets.
The proposed fixed native catalog create profile uses the existing catalog
actions, PostgreSQL 18 and a generated private DB password. It intentionally
does not publish a web port until restore and identity verification. Creation,
PostgreSQL restore, OIDC reconnection, login, and recurring backups remain
separate gates. No changes to RomM: owner deferred cross-engine conversion.


### Authentik OIDC diagnostic extension (November 29, 2026)

Owner authorized additional read permissions for the existing service account to troubleshoot Mealie OIDC. Proposed fixed GET tools read OAuth2 provider scope references and strict redirect URI summaries, scope mapping names and a comparison against the reviewed address-specific email mapping, user verification-match booleans, and event action/timestamp summaries. No raw email addresses, arbitrary attributes, expressions, client credentials, tokens, raw event context, or writes. Global view permissions are broader than per-object grants; use object-scoped grants when feasible. Do not grant add/change/delete, superuser, impersonation, or expression execution. Policy bindings and entitlements are not used by this extension; remove unnecessary grants. Verify API authorization after image deployment and Action control refresh; matching an expression or stored address does not prove the address was independently verified or that a token actually contains the claim.

Mealie native catalog installation succeeded and the owner verified the PostgreSQL restore counts (66 recipes, six users, six groups). Owner accepted the temporary Tailscale Serve all-interface override and confirmed HTTPS connectivity from Mealie with certificate verification; a persistent local DNS record was configured and observed. The owner added the private redirect URI and restored OIDC configuration; Mealie login rejected the email_verified claim. The owner created and assigned an address-specific scope mapping, but login still failed. SSO, production backup restore testing and security review remain pending. Keep source and recovery archives. No private URLs, addresses or user data in this document.


### Verified MCP and migration follow-up (November 29, 2026)

PR #48 basic Authentik reader deployed; all four read actions returned application, provider, group and flow metadata. PRs #49 and #50 native Mealie profile enabled and preflight passed all 12 checks; create job 9683 SUCCESS, both containers running with expected host mounts and pinned app image. Owner verified PostgreSQL restore. The web port was initially unpublished; owner subsequently configured private OIDC and Serve access. Login page reachable; email_verified rejection persists. Owner explicitly accepted temporary all-interface Serve override, which restored certificate-verified connectivity. UniFi DNS record observed; no assumption of WAN isolation. PR #51 merged with diagnostics CI and PR build success; owner reports repull and action refresh. New actions absent in existing chat, so live authorization, production image and current action visibility still need independent checks in a fresh chat. Existing provider read succeeds. No additional permissions or redeploy until the layer that failed is identified. Keep identity attributes administrator-controlled, avoid blanket true claims, compare scope selection and actual token claims without exporting tokens. Disable unused one-time create flags after completion; never self-redeploy.

### Native MCP/tunnel cutover (November 29, 2026)
PRs #54 and #55 validated and merged. Owner performed staged native TrueNAS installation, encrypted transfer, final quiesced copy, and cutover using same connector and tunnel identity. Verified both containers running on NAS and originals exited; all seven representative integration reads passed through replacement. Existing controlled-write mode restored without broadening allowlists; three Semaphore templates listed, no wildcard, no write test executed. All one-time creation flags remain disabled in production Compose. UniFi syslog LAN-only UDP listener enabled and new gateway events received; no public ingress, source filtering not independently audited. Owner retains encrypted independent recovery and stopped legacy deployment. Private configuration never exposed to model. First scheduled replication of new datasets not yet verified. See stacks/homelab-mcp-truenas; no self-redeployment or generic execution capability.

Mealie follow-up: owner confirmed OIDC login after correcting verified-address match; native database backup helper PR #52 merged, manual production dump catalog check passed and isolated restore recovered expected counts. First scheduled backup and post-migration replication remain unverified. Keep source archives.

### Independent TrueNAS API transport (November 29, 2026)
Gaming host shutdown exposed legacy proxy DNS dependency for TRUENAS_URL; MCP tunnel, Semaphore and UniFi still answered. NAS UI reachable via LAN/tailnet. Native HTTPS returned self-signed localhost certificate on NAS-originated path. Inspect DNS, TCP, certificate, Serve status/listeners and occupied ports; do not disable TLS. Owner added unused separate tailnet-only Serve HTTPS port targeting loopback HTTP, verified trusted TLS, HTTP 200 and WebSocket 101 from MCP, backed up private env, changed only TRUENAS_URL and manually redeployed native app with same image pins and connector identity. Authenticated system/apps/alerts/shares/pools, Semaphore and UniFi reads passed. Keep exact endpoints and rollback copies private. No privilege expansion or self-redeploy. Review prior all-interface Serve exception, ACLs and persistence; absence of matching debug env variable does not establish isolation. Audit other integrations separately.

### On-demand local engineering (owner decision)
Use bare-metal Mint workstation for Docker Sandboxes if compatibility/KVM checks pass, no paid cloud compute. Kits define test tooling/instructions, not production authority. Separate test credentials, network and synthetic fixtures from production. Use Git/CI and narrowly scoped MCP or Semaphore for approved deploys. Future power runbooks use LAN WoL from always-on runner and graceful shutdown with active-job/session checks, fixed targets and independent verification. Remote sandbox orchestration not yet deployed.

## December 10, 2026: gaming workstation power control

PR #75 merged at 230af3a25505ac91f93698e8b0904276b38e3cc0 after diagnostics and build CI success. Owner deployed the published MCP image sha256:2b7f7d0c6b203f70d902d48cb86be7c75d0537cfcdee54ef871a73d8ec7de948; live container inventory matched and tunnel image unchanged. Both new tools visible and read-only preflight succeeded. See scripts/gaming/README-power.md for installation, exact commands and rollback.

Two fixed task entrypoints (semaphore_wake.py and semaphore_shutdown.py) use separate forced-command SSH accounts, pinned host keys, exact sudo grants, root-controlled helpers and private fixed targets. Wake emits LAN magic packets from the always-on NAS. Preflight now verifies project 1 templates 4 (Gaming Rig - Power On) and 5 (Gaming Rig - Power Off), both execution-allowlisted. Owner installed host helpers, dedicated credentials and separate private variable groups. Owner reports temporary key copies removed and SEMAPHORE_GAMING_PREPARE_ENABLED=false followed by manual redeploy; post-redeploy preflight succeeded. Effective create flag and all negative SSH tests were not independently verified. Never call the create action merely to test whether it is disabled. Do not widen execution scope or expose keys, addresses or private policy values.

PRs #76–78 corrected shutdown guards for idle native/system Flatpak Sunshine and expected local auto-login. Require a trusted root-protected executable identity, zero reported NVIDIA encoder sessions and explicit idle GameStream state for the Sunshine compute exception. Quit the Moonlight application, not just disconnect, to release its retained session. Close Steam, save work, stop AI workloads and containers. Known gaming/AI processes, other GPU compute, running default Docker containers, unexpected sessions, shutdown block inhibitors and missing diagnostics block. Root-owned private shutdown-policy.json selects the expected desktop UID; allow at most one local seat0 X11/Wayland user session and one restricted remote runner session. Native logind PowerOffWithFlags(1) retains root inhibitor checks; no force, ignore-inhibitors, session termination or fallback. Guard is a snapshot, not complete idle proof; unknown CPU jobs, software encoding, other container engines, unsaved documents and races remain possible. Require explicit owner authorization for each shutdown; no scheduled/autonomous shutdown.

December 10 PST live results: task #10 used PR #78 (1d63d40677427550dfdb5b13b0bfbc9edf4df050), returned accepted=false without blocker, and owner physically confirmed power-off. Task #11 sent wake successfully and owner confirmed full Mint boot and persistent Steam library. UniFi reported wired connectivity but its cached connectedAt is not proof of fresh boot. PR #79 (881336c27e9fb5d80c39f7cafb00bbe5cecd4342) merged after both CI workflows and 107 tests passed; client distinguishes request_accepted, blocked, host_acknowledged_transport_error, outcome_unknown. Acknowledgement and clean SSH exit are separate, state_verified is false, uncertainty retains nonzero task exit. Verify actual state independently before retry; never interpret task color alone as physical power state. PR #79 live reporting not yet exercised; no MCP rebuild or host reinstall needed. Post-boot Sunshine/Moonlight and Tailscale connectivity and TrueNAS restricted SSH persistence across configuration regeneration still require verification. Local AI Docker/GPU/Sandbox integration remains future work; verify compatible engine/toolkit, container GPU access and workload lifecycle without weakening shutdown guards. See scripts/gaming/README-power.md for source and rollback.

## December 16, 2026: fixed SATA-to-NVMe pilot lessons

PRs 80/81/86 added staged qBittorrent pilot: exact leaf and absent target, matching recent independent snapshot identities, stopped source, durable receipt, fixed local one-time replication, recorded GUID and exact latest snapshot/zero-written checks, root ownership/ACL/properties, catalog path-only change. No overwrite, destroy, arbitrary RPC or automatic replay. All preflight checks passed and stop/copy/switch succeeded. Full-config post-update hash did not match; job history masked values, so no exact diff established. Owner-reviewed manual startup after operational settings check, live target mounts verified. Do not treat this as successful automated start. PR 87 (4c1c6c809c14960d53886b30ec9a74cebfc99ec5) narrowly separates generated metadata from user settings for future receipts; exact pre-switch hashes and legacy receipt guard remain. No wildcard field exclusions. Status adds fresh replicated leaf identity check. Production deployment and negative/pending backup result verified; positive result and automated normalized start still untested. Do not repeat completed stages or reset receipt. Disable temporary pilot/admin scope using independent owner deployment. Before next app require verified new backup, app functional checks, app-specific storage/permissions/dependencies, stopped consistent data and independent recovery. Keep source and rollback material. Source code and live state, not this checkpoint, govern actual permissions.

## December 20–21, 2026: staged migration and authentication lessons

PRs 95–96 added fixed rolling image read-only plans and opt-in routine backup preflight/run/status for Semaphore and RomM; read-only restore memory readiness, ACL preview, ABS preview and readiness diagnostics. No guarded rolling update execution. Owner manually updated Semaphore PostgreSQL 16-trixie rebuild (same 16.16 version), installed reviewed restore verifier/wrapper and rolling evidence helper; live running app and DB image identity match reviewed candidate. Post-update logical dump verified by metadata; restore of new archive pending. Keep 4 GiB restore guard; large reclaimable ARC is not alone proof of safe headroom, do not add full ARC to MemAvailable. Routine backup remains disabled; don't broaden scope to run an existing cron.

PR 97 merge 4013fc953f492a82c62bbd09982bc55045b7e142, production image sha256:d1bb2db24db9e3c84b627a8083d4dae0473616041b7f3d746b885ae41c4b8140 deployed and actions live tested. Fixed Audiobookshelf staged receipt and exact source/target checks; stop/copy-config/copy-metadata/switch/start all SUCCESS, status independently verifies both replicated leaf identities. No overwrite/replay/source deletion. Owner stopped SQLite review passed matching DB and sidecars and integrity_check on scratch copy. Installed helper initially rejected atime-enabled live dataset; owner verified exact read-only ZFS snapshot mounts (automount via stat/findmnt), matching GUIDs and zero written since snapshot before/after, then used verified source helper with temporary snapshot-path and read-only mount check adaptation. Permanent snapshot-based helper and negative tests pending; do not weaken guards or change dataset properties. Preflight initially passed but stop denied due stale effective allowlists; add explicit safe scope readiness in future. Verify effective env allowlisted nonsecret keys, not just saved file; stop/start and saving unchanged Compose may preserve old container. Owner recreate with exact reviewed config and existing cached image, no pull/build; never self-redeploy. Manual periodic snapshot task run 7 accepted with null (non-job RPC), confirmed actual task and replication success separately; no generic on-demand backup MCP action. Cron job run with job flag for reviewed fixed tasks. Prefer bounded preflight and explicit confirmation for future fixed on-demand backup actions, not arbitrary cron or snapshot task IDs. No new tool or code changes authorized by this record.

## December 21, 2026: guarded on-demand backup execution verified

PRs 99–100 supersede earlier disabled/pending backup checkpoints. The fixed routine profiles are semaphore, romm, authentik and mealie. Exact root cron commands, canonical protected helper and ancestors, current running app, private archive metadata, recent successful isolated restore marker and clear prior receipt are required. Mealie's installed path is /mnt/Backup/system/mealie-backup-runner/mealie_db_backup.py, not mealie-recovery. The owner supplied installed Git blob hashes matching reviewed source for all four scripts. Review actual installed helper bytes before any new execution; metadata-only preflight is not byte verification. Require explicit owner authorization, enabled fixed profile, fresh exact plan confirmation and helper_reviewed=true; verify tracked job plus newer private archive metadata. No automatic retry or receipt reset on uncertain/failed attempts.

Fixed snapshot profiles nvme-appdata (task 7 / replication 3, recursive, 30-day source and source-matched replica retention) and personal (task 5 / replication 2, nonrecursive, 14-day source and 30-day replica retention) passed exact policy and baseline checks. Require explicit retention/replication review, no concurrent maintenance, fresh plan confirmation and policy_reviewed=true. Invoke existing snapshot task only; automatic replication, existing expiry policy applies. Null acceptance is not success; verify newer matching source/replica identities and completed replication via status. No arbitrary cron/task IDs, direct replication invocation, policy edit or deletion action. Session-visible jobs cannot exclude all external work. SATA appdata excluded. All six live tests completed Dec 21 Pacific; see storage-backups.md. Authorization is per operation, not standing permission.

PR 99 also implements permanent exact read-only snapshot-based ABS SQLite scratch review and explicit admin scope preflight. CI passed; do not replay completed migration to test the helper. No production retest of revised SQLite helper. Preserve source leaves and prior recovery material.

## December 21, 2026: guarded Semaphore rolling updates and owner priorities

PR 102 implements a fixed opt-in Semaphore application-image update pilot. The four rolling execution actions are deployed and exposed. Default TRUENAS_ROLLING_SEMAPHORE_ENABLED=false, verified live. Leave disabled until a genuine different running image/target is established. Read-only preflight correctly blocked on DIGEST_BOUND_PLAN_UNAVAILABLE, RUNNING_IMAGE_ID_UNVERIFIED and DIFFERENT_TARGET_NOT_VERIFIED; no production update attempted. Exact per-run owner authorization and release/recovery review required. Verify actual installed helper and fresh owner runtime identity evidence, recent matched independent replicas, completed fresh routine backup, owner-quiesced exact stopped snapshots of config and database, original private configuration and pins retained, original app restarted and fresh markers. Exact digest-bound plan and confirmation; only app image changes, database/prepare definitions preserved (unchanged services may still be recreated). Durable pending receipt before submission; verify tracked job, exact config, mount and running identity, owner functional test and new tracked post-backup before finish. No retry, generic app update or rollback. Snapshot metadata cannot establish quiescence; no guaranteed cross-tool serialization. RomM excluded until legacy binds, anonymous volume and recovery coverage verified. See reviewed source, README-admin and current live preflight; no standing write authority.

Owner explicitly deprioritized TrueNAS RAM/ARC analysis, tuning and scheduling changes. Normal ZFS caching is expected; do not repeatedly flag high utilization or ARC size, or start another memory optimization project. Keep the actual restore verifier's 4 GiB MemAvailable admission guard unchanged, never add all ARC to it or bypass it. Report genuine pressure (OOM, swapping, degraded workloads) or actual blocked/failed restore when relevant; a diagnostic below the guard alone is not a general host incident. Continue with guarded update recovery coverage and remaining recovery/storage work rather than memory tuning.

### December 21, 2026 Pacific: SATA on-demand backup candidate
Extends the earlier fixed profiles with opt-in sata-appdata, task 3 and replication 1 only. Live projections: recursive source USB_Storage_Space/appdata at midnight 14 days, local recursive target Backup/appdata at 04:00 30 days; 31 matching source/replica datasets, no session-visible running/waiting jobs, last manual job 19942 SUCCESS. Raw replication settings (association, exclusions, retention mode, from-scratch and restrictions) must pass exact deployed preflight; no assumption based on projections. Existing automatic NVMe/Personal logic unchanged. SATA requires separate exact replication confirmation derived from newer source identities and previous matching replica, unless scheduled replication already completed. Durable snapshot and replication fences, job identity/start timestamp, confirmed GUIDs and matching destination evidence; no retry, arbitrary task, direct deletion or policy edit. Enable only after review, CI, owner deployment and action refresh; no new grants. Explicit per-phase authorization and retention review, no concurrent external maintenance. See README-admin.

### December 21, 2026: SATA production checkpoint and HA recovery boundary

PR 111 owner-deployed and refreshed. Effective snapshot backup list nvme-appdata,personal,sata-appdata verified via live SATA preflight after owner removed stray trailing apostrophe. Dec 21 owner authorized snapshot and replication test, status COMPLETE with exact job 20232 SUCCESS and matched snapshot identities. Keep explicit separate per-phase authorization and exact confirmations, policy review and maintenance checks for future runs; no blanket permission or replay. Existing local retention applies. Offsite work deferred by owner. New HA destination evidence candidate is read-only metadata only; no HA restore execution, VM controls, radio/Thread changes, raw archive contents or new permission. See operations recovery runbook; keep keys and exact private VM config outside Git.

December 23: RomM post-NVMe logical backup helper PR 116 merged and owner installed/tested; cron 3 fixed path unchanged, source mount now NVMe. Existing routine preflight passes but is metadata only; review actual installed bytes for each execution. Guarded SATA snapshot/replication for stopped RomM job 25916 verified; per-phase authorization unchanged. NVMe post-cutover preflight fails until matching new baseline is established; verify scheduled task before any on-demand execution. PR 118 updates deployed truenas_romm_recovery_preflight and rolling preview to current NVMe replica identities; owner recovery diagnostic retains historical SATA assumptions and its hash-pinned smoke-test compatibility. Revise owner helper separately; do not bypass checks. Historical truenas_deploy_romm is create-only and must not replace/redeploy existing app. No generic app editing or dataset-copy authority. No new privileges.

### December 23, 2026 Pacific: independent PCTX diagnostic pilot

PRs 124–126 completed isolated Code Mode tests, a fixed three-function read-only diagnostics MCP, and separately published PCTX/gateway and diagnostics images. PR 126 merge 6d3b37ba726fca1d524f4484c01bef9b3b809b41. Owner verified exact registry digests and installed a separate standalone Compose pilot, not a native app. Private NVMe appdata configuration root 0700 and files 0600; preserve owner-controlled config, image pins and rollback copies. A dedicated READONLY_ADMIN API identity has no shell, SSH, sudo or SMB access; its backend role is broader than the three exposed functions. Key resides only in diagnostics. Reused the existing verified TLS listener after native HTTPS failed self-signed verification; no TLS bypass. No change to original administrative MCP or tunnel.

Owner verified direct API reads, authenticated gateway, missing-bearer rejection, and a three-function live batch (1.042 seconds, 4,100 returned bytes). Pre-tunnel targeted egress checks passed for diagnostics reachability and blocked raw PCTX port, administrative MCP, NAS API and one external IP from PCTX. PCTX uses an internal execution network; the dedicated tunnel uses a separate internal ingress and outbound bridge. PCTX remains on internal networks only by design. No published ports. Three containers healthy after adding tunnel. Owner reported standalone PCTX success and subsequent successful three-diagnostic batch in ordinary Chat with the combined HomeLab plugin selected (18:50:51 Pacific December 23); zero direct calls or writes. Combined app bindings and private owner-only sharing independently verified; direct reads and bundled skill passed in earlier selected-plugin tests. Initial missing tools resolved after static discovery configuration and elapsed time, but causation and persistent availability are unproven. No infrastructure or permission changes for plugin consolidation. HomeLab primary, retain original packages and both separate app registrations/tunnels. Subsequent independent PCTX execution at 19:05 Pacific December 23 passed all three diagnostics in one sequential batch without truncation. Owner reported all post-tunnel checks passed at 19:07 Pacific: exact network memberships, internal execution and ingress networks with expected peers, no published ports or privileged containers, permitted diagnostic and gateway connectivity, blocked raw PCTX port from diagnostic peer and blocked administrative MCP, NAS API, LAN HTTPS and external TCP test from PCTX with reachable host baselines. No configuration changes. These targeted point-in-time tests are not exhaustive isolation proof; recheck after relevant changes. Effective audience review, recovery/replica evidence and representative workload benchmarks remain required. See stacks/pctx-pilot/README.md. Do not infer token savings from synthetic fixture byte reductions or CPU/memory samples. Do not grant arbitrary RPC, write functions, admin credentials, extra network reachability or generic host execution. Keep original administrative path and distinct tunnel identities.

### December 23 evening handoff

Combined HomeLab v0.1.29 and both preserved app bindings verified; existing daily Health Watch PCTX routing saved and independently re-read. Next gate is December 24 scheduled 04:15 Pacific NVMe snapshot task 7 / replication task 3: verify completed job, matching RomM parent and three leaf identities, fresh guarded preflight and independent PCTX configuration replica. Review available Audiobookshelf patch separately after recovery checks. Then plan separate cold Semaphore and Authentik migrations, with consistent logical archives, matched replicas and source-helper updates. Original MCP storage migration last, owner-controlled independent console and exact image/config recovery. Five-container native lifecycle is a future candidate, not deployed or authorized by this checkpoint. Keep separate administrative and diagnostic security boundaries and distinct tunnels. No automatic retries, cleanup, restarts, permissions, feature upgrades or ARC tuning. Resume Humboldt separately; Mint GPU compute and Sandbox verification remain pending.

### December 24 evening handoff
Six selected appdata cutovers complete (ABS, qBittorrent, Plex, Mealie, RomM, Semaphore); Semaphore independent post-cutover NVMe replica gate pending. Owner-approved task 38 fixed template 1 passed from PR 130 merge; marker HOMELAB_SEMAPHORE_RUNNER_OK verified. This proves local checkout/Python runner, not external credentials/hosts. Earlier task 37 also reported successful after cutover; do not repeat power operations. PR 131 merge 8e2a5ea7189e237520764ceeac7d92ba94472373 updates Semaphore rolling preview/execution to exact NVMe mounts including prepare, task 3 and all three matched identities; cold snapshots on two NVMe leaves, NVMe/Backup headroom, existing authorization and fencing unchanged. Historical create-only paths and other SATA migration defaults intentionally preserved. Old SATA rolling receipts fail closed; preserve and inspect, never delete to bypass. Both premerge checks and main push build #178 passed; image sha256:0bc8654a288a674f6e52b0b6fde74f3d85259122a4417e8affea27917cf7c140 published and owner manually deployed; live MCP and unchanged tunnel running. Read-only rolling execute preflight disabled, no plan; image markers/different target/recovery/tracked backup incomplete. No upgrade initiated. CI workflow query defaults to pull_request: for merged production commit query event=push and verify build-and-push job logs/tag/digest. No new tools introduced; existing action responds, no refresh needed solely for source changes. Do not enable rolling execution just to make preflight pass.
Verify Dec 25 scheduled task 7/replication 3 baseline, policy and Semaphore identities before Authentik. PCTX and direct admin boundaries unchanged; separate tunnel and original packages retained. Check scheduled Health Watch actual execution separately; no duplicate watch. MCP storage last, owner console only. No automatic retries, cleanup, memory tuning or offsite work.

### December 27 evening checkpoint
Semaphore NVMe baseline passed Dec 25; rolling execution remains disabled, runtime image/target and separate execution preflight requirements unchanged. Authentik helper PR 133 merged and owner installed exact reviewed blob with private rollback; cron 4 remains unchanged and scheduled archive/replica passed Dec 26. Original MCP storage cutover performed only through owner native console: captured actual saved config and private env/image identities, cold transfer from matched independent snapshots, validated receipts and SQLite, exact three hostpath changes and owner start. No self-redeployment, image rebuild, permission change or action refresh. Independent PCTX available during main tunnel downtime; do not couple pilot migration to main MCP deployment. Next verify Dec 28 scheduled SATA, HA and NVMe gates. Native PCTX plan only: capture current private compose and effective pins, verify independent replica, retain restricted execution/ingress networks and distinct tunnel; owner stop old before start new, repeat all network isolation checks and test both connectors, rollback with no parallel tunnel. No automatic writes or expanded grants. HA backup restored with existing credentials on previous private Tailscale route; no ACL or bridge modifications. UniFi owner restored SIEM forwarding and one new gateway event verified. Existing daily Health Watch remains appropriate; no duplicate automation or claim scheduled PCTX execution verified.

### December 28 — native PCTX operational
Dec 28 overnight SATA, HA and NVMe gates passed (see storage-backups); PR 134 merged and live KB retrieval verified. Owner-only PCTX migration completed: exact original Compose recovered with private interpolation inputs, 15 configured env entries and images matched runtime; native candidate raw per-service env files and normalized effective config matched. Stopped original three containers before installing new custom app; retain stopped originals and private bundle. Both native apps independent, no parallel tunnel, image rebuild, credential/permission change or action refresh. Live direct and PCTX diagnostics passed, 10 apps RUNNING; owner runtime equality and four network membership/internal/peer checks passed, seven targeted connectivity tests passed with host baselines for blocked targets. Do not infer exhaustive isolation or failover/restart testing. Dec 29 scheduled replication of new files remains pending. Next design narrowly scoped read-only backup/replica and mount/recovery evidence, review backend enforcement and CI before publishing; measure equivalent real direct/batched workloads including discovery and failure behavior, do not infer token savings from byte counts. No generic RPC, admin credentials or write tools in PCTX. Existing daily Health Watch unchanged, actual scheduled PCTX use unverified. Rolling execution disabled; keep independent native UI/console recovery, no self-redeploy.

### December 29 Pacific — guarded PCTX release and scheduled isolation operational

Supersedes December 28 pending gates. PRs 137/138 added the fixed native homelab-pctx release controller; separate TRUENAS_PCTX_RELEASE_ENABLED=true verified after owner deployment. The only mutable fields are the two reviewed diagnostics/PCTX image pins. Plan validates exact saved Compose, expected service/network/security/env-file layout (including optional empty ipam mapping), actual running references and identities, successful exact main push release jobs, commit-tag registry manifests/digests, retained prior image pair and fresh matched configuration replica. Require fresh per-release owner approval, release_reviewed and recovery_reviewed, exact plan confirmation; persist pending receipt before asynchronous submission. Never treat job acceptance as success. Inspect status, tracked job, exact config and runtime refs, independently test both connectors and isolation. Finish requires exact confirmation plus functional_reviewed and isolation_reviewed; host_evidence_reviewed=true rechecks fresh marker. No standing deployment permission. Retained-pair rollback requires fresh separate plan/approval from exact verified target; failed/unknown jobs or drift require owner review, not retries or receipt deletion. No live rollback test yet. Local lock is not a cross-UI atomic CAS; no concurrent maintenance. Original administrative MCP always owner-deployed from independent console, never self-redeploy or parallel same-identity tunnel.

PR 139 merge 5cf719f97a1fadb2a699a898eae10a823be55d4f: exact production release workflow 52695034746 success; owner approved plan, tracked job 49968 SUCCESS, exact runtime references verified; new backup audit and both connectors tested, manual isolation checklist passed, receipt COMPLETE. First real guarded release completed. No live rollback attempted. PCTX read-only fixed health_summary and backup_audit now available; see model-access and storage-backups.

PR 140 merged 87e688f51156e149ff91aeab82b525fe693a57e5; adds fixed pctx_release_isolation(plan_id) reader and optional reviewed host evidence at finish. PR 141 b7f633de86999d6986cef4f78098d398d859c341 corrected dual-stack assumption; PR 142 1d123299488c3e15f7efad74091a3ec416b50221 handles independently verified missing IPv6 listeners/routes. All relevant CI and post-merge host helper tests passed. Owner installed hash-verified helper blob b86ccbfaa63359f38e72a9cd6c04eaaa162b0186 from scripts/truenas/pctx_isolation_verify.py, retained prior versions privately. Fixed root-only helper and marker directory under Backup/system/pctx-isolation; no arbitrary arguments, remote invocation, Docker socket grant, new credentials, mounts or permission changes. Owner native cron 7 enabled */5 * * * *, root, exact command /usr/bin/timeout -k 5s 120s /usr/bin/python3 -I /mnt/Backup/system/pctx-isolation/pctx_isolation_verify.py. Manual PASS 23:24:14 Pacific; independent reader PASS at 23:30:01 Pacific on new marker, consistent with scheduled execution; configured cron metadata verified. Reader accepts only fresh root-private same-mount marker metadata bound to exact current four container IDs and successful release, max age 15 min. No raw marker contents or general filesystem reader. Manual reviewed checklist remains available, not automatic fallback. See scripts/truenas/README-pctx-isolation.md. Preserve helper hash, local ownership/ACL requirements and cron identity; no new cron, duplicate automation or remote execution. No production networking changes were made.

All original IPv4 checks passed; dual-stack assigned addresses, peer raw port unreachability and exact network memberships passed. IPv6 admin NO_LISTENER, external NO_ROUTE, NAS API/LAN NO_TARGET: explicit current non-exposure, not positive-baseline blocking or exhaustive IPv6 firewall proof. Any reachable restricted target fails; unexplained missing baseline, unexpected kernel errors or changing metadata remain unverified. A failed run before invalidation or same-ID restart/network drift can leave prior result visible until next check/expiry. No signed attestation. Review failure rather than relax checks. No ARC tuning, offsite work or rolling enablement.

### December 30 Pacific — guarded app-update and storage releases complete

PR 144 merge 6a5adf26eba5af8d587b41e69a1edee47d6a4298, main release run 52801087664, job 51751 SUCCESS and receipt COMPLETE; PR 145 merge 34e3069c63467a8cdb19bcb1a7a5f6e8506330df, main release run 52804627518, job 51811 SUCCESS and receipt COMPLETE. Both applied exact reviewed image pairs through independent administrative MCP, recent matched configuration replica and retained predecessor verified. Both connectors and fixed diagnostics independently tested, action snapshots refreshed by owner. Latest scheduled isolation marker PASS at 09:55:01 Pacific for PR 145, bound to exact current containers; intermediate unavailable markers were not treated as pass. No new RPC, permission, network route or administrative MCP change. Retain private rollback material; no live rollback test, no exhaustive isolation proof. Do not publish plan IDs. No standing release approval.

Existing Health Watch saved and reread December 30: twice daily at 08:20 and 20:20 Pacific, enabled, all four fixed PCTX workflows once when available, exact current private isolation reference, preserve all deeper direct checks and thresholds, sequential bounded fallback then direct reads for missing evidence. Morning scheduled report recorded PCTX and direct access and successful backup audit; actual per-action invocation trace unavailable. First scheduled assessment after latest routing change must report commissioning of all four fixed actions and current marker even if healthy; subsequent runs quiet when healthy. No duplicate monitor or schedule change. Direct MCP may be faster for simple individual reads; compare matched evidence, not character counts as token/billing measurements. Next: verify scheduled commissioning, then recovery readiness and Semaphore-specific bounded diagnostics, controlled comparison and separately authorized rollback test. No ARC tuning, offsite, cleanup or rolling changes yet.


### December 31 Pacific — administrative MCP lifecycle commissioned

PRs 148–157 established independent read-only host preflight (Semaphore project 1 template 7) and fixed root-local deployment controller (template 8, separate restricted SSH credential). PR 157 credential gate accepts the commissioned explicit locale only; task 49 REMOTE_READY, task 50 preflight passed all seven checks. No generic shell or RPC, no remote status, finish, image selection or approval. Exact release/registry review, cached old/new images, protected private recovery bundle, stable configuration/runtime baseline, fresh 15-minute local approval, durable receipt before single native app.update, native job identity and exact target verification, owner functional review remain mandatory. No retries or receipt deletion for uncertain outcomes.

PR 158 exact main push 52926384254, merge 0a432a0bfd427e334886d4023b7a35433a8c5e6a: task 51 deploy job 54218, task 52 exact reverse rollback to PR 147 job 54255, task 53 reapply job 54290; each Semaphore task SUCCESS, owner-local receipt COMPLETE and both connectors passed bounded checks. Final image running 00:38 Pacific, all ten apps running, three pools online, zero active warning/critical alerts. Tunnel pin unchanged. Native job argument field masked, not independent proof of submitted bytes; exact resulting configuration independently checked. Submission initiated through existing administrative MCP Semaphore action, execution independent of that container, not independent initiation. Prefer owner native Semaphore UI for future administrative MCP release launches; never directly self-redeploy through active tunnel. Owner restored template environment probe and removed plan ID. No standing authorization.

PR 159 merge 72dc6334f5fce08aa634937d33cec586db8f0db0, pre/post-merge 53 synthetic tests passed. Owner installed exact host blob fbd6d2a636f6e56f9f480264bbef12b34135e775, preserved prior helper, credential check passed, owner-finish 54290 returned COMPLETE (idempotent check, not a fresh transition). New root-local owner-prepare deploy/rollback and owner-finish commands documented in scripts/truenas/README-admin-mcp-host-execution.md. Prepare requires independently reviewed exact main push and registry, explicit terminal approval, cached pins, exclusive maintenance, verified local bundle, receipt lock and final baseline check. No remote exposure or submission by owner commands. New prepare has synthetic coverage but no live creation yet; exercise at next legitimate separately approved release. Unused/expired approval, interrupted archive or unknown receipt blocks; explicit owner reconciliation only. Preserve root-only files, same-dataset recovery bundles and prior receipts. Install using canonical absolute staging path outside import directory (no ..), exact blob verification and protected backup. No MCP rebuild or action refresh for host helper. Credential persistence across reboot/upgrade untested; do not edit account or auto-repair. Next separately authorized PCTX rollback/reapplication with isolation and both connectors; no administrative redeploy merely for testing. Keep rolling maintenance disabled pending workload-specific gates.

### December 31 Pacific — commissioning completion and maintenance hold

PCTX rollback 57301 and reapply 57474 verified SUCCESS and receipt COMPLETE, exact pinned refs, both connections and fresh identity-bound isolation PASS; all four fixed PCTX workflows passed after reapply. Administrative MCP untouched. Do not rerun completed lifecycle. Existing Health Watch independently reread: saved job 57474 private reference present and superseded reference absent, enabled, cadence unchanged 08:20/20:20 Pacific. Scheduled execution under new instructions not verified. Keep plan IDs private, no duplicates or new permissions. Host marker unavailability is not proof of failure; use exact owner-installed verifier locally if needed, never bypass gate.

Semaphore owner-published runtime markers verified both running IDs match registry candidate; cached PostgreSQL tag mismatch alone not actionable. Both read-only plan and execution preflight correctly declined absent different target. Backup/restore/replica evidence passed, authenticated API reads passed; no complete idle proof. Execution disabled, untested and deferred until meaningful candidate. Catalog changes deferred; see operations. Next design HAOS VM-scoped lifecycle with read-only identity/storage/backup baseline, exact native API contract and explicit separate approvals, graceful actions, durable tracked job/status and independent authenticated HA recovery; preserve console and radio, no arbitrary VM target, force-stop, legacy VM or automatic retry. Review and test before deploy; no standing writes.


### December 31 Pacific — simplify administrative releases before HA commissioning

Owner prioritized reducing manual deployment handoffs. PR 163 is merged (08bb299ff9a48762377b49081e18f96768e999a1, main push 53094222680); candidate image sha256:7faabd8bd63d57a7f9560daa8798f09b14e6054c234c087061dcd201233f755c built/published, not deployed. Keep PR 158 running while commissioning the host-only owner-release orchestration. Candidate consolidates exact public GitHub release/CI validation, commit-tag pull and independently reviewed manifest digest comparison, existing root-local recovery bundle/approval, single native submission and bounded job polling into one local terminal command. Reuses existing receipt and credential gates; no extra remote access, new service, Semaphore environment edits or plan transfer. Local initiation is independent of the MCP being updated, and the original Semaphore bridge is retained unchanged. Owner still explicitly approves the release and separately attests independent functional checks; Action refresh remains manual when needed. No auto retry, auto rollback or standing authorization. Exact reviewed helper installation and live commissioning pending; see host-execution README. Do not confuse a successful native job with complete functional recovery or claim automated independent review before it exists.


### December 31 Pacific — owner-release and HA read-only commissioning

PR 164 (merge 136cc5d9e1c21b9244afe8ab7bb9f41d4a63e24c, installed helper blob 1c0ffb2e0a852ec384c63ae1cbc9b707bd65729c) passed post-merge CI. Owner executed the verified helper installation and owner-release for PR 163; native job 57789 VERIFY_REQUIRED with native job and target config verified, then owner-finish COMPLETE. Independent live checks verified exact running PR 163 digest, unchanged tunnel pin, both MCPs responsive, 10 apps running, 3 pools online, 4 replication tasks successful, 3 existing root replica pairs fresh, HA Core/Supervisor running/healthy and 18 integrations loaded, zero repair issues at that observation. Session-visible recent jobs did not independently return job 57789; native job evidence was owner-reported from the helper. No Semaphore environment or private plan ID transfer. Owner refreshed TestApp tools and all three new HA read-only actions succeeded. Continue using reviewed owner-release for future legitimate administrative updates; separate owner functional-review confirmation and Action refresh still required. No standing approval, no automated rollback, no self-redeployment.

The HAOS VM zvol backup now uses snapshot task 8 (daily 03:30 Pacific, 14 days) and local push replication 4 (30 days, read-only target Backup/HAOS-VM). Initial job 57711 SUCCESS, exact snapshot GUID/creation pair matched, current policy and read-only target verified live by truenas_ha_vm_backup_audit. First scheduled run and actual retention history not verified. Guest was briefly suspended during initial snapshot, resumed; suspend_on_snapshot=true confirmed. Core 2026.12.4, Supervisor 2026.12.4, OS 19.0, three apps, no offered updates reported at 21:52 Pacific. VM 1 running, 2 vCPU, 4 GiB, 32 GiB zvol, one USB and one NIC, loopback display, shutdown timeout 90s. No immutable private binding or isolated full restore proven; native backup archives, disk replica and configuration recovery remain distinct.

### HA VM lifecycle candidate (disabled)

Reviewed installed TrueNAS 27.0.1 native method metadata and public v27.0 contracts: vm.stop is a job, use id 1 with force=false and force_after_timeout=false; vm.start is synchronous initiation returning null with overcommit=false. Never use vm.restart or poweroff; a restart is two separately approved stop/start phases. No arbitrary target or guest controls. Source candidate adds fixed truenas_ha_vm_lifecycle_preflight, execute and status. Explicit admin and lifecycle opt-in, private SHA256 binding of UUID, exact zvol name and ZFS GUID, and a separate owner recovery attestation bound to that identity are required; all default disabled. Verify installed API exposes exact zvol GUID and locked/read-only properties before enabling; no fallback to names. The code cannot itself prove an isolated restore from an environment setting. Owner must independently commission isolated disk/VM and guest recovery with no shared USB, production LAN, duplicate controller or changes to Matter/Thread; verify private configuration recovery, console and administrative access. Review exact identity and recovery evidence privately, never publish hashes or actual identifiers. Keep lifecycle disabled until these gates are met.

Fresh in-memory one-use five-minute confirmation binds operation, identity, device/config hash, stable initial state/PID and latest matched replica/job. Requires healthy pools, idle native VM/storage jobs, running authenticated Core and healthy supported Supervisor, loaded enabled integration entries and idle HA backup manager before stop; start does not require stopped guest to answer. Owner review explicitly covers outage, backup/restore and maintenance exclusivity. Same-process async lock and persistent file lock; exact receipt written/fsynced before one fixed RPC, no retry after unknown response. Stop tracks exact new native job ID/method/arguments/time and STOPPED; start has no native job, checks null acknowledgement, RUNNING and authenticated Core/Supervisor/integration readiness. Pending, failed or unverifiable receipts block further submission; explicit local reconciliation only, no deletion or auto retry. Confirm actual persistent /data mount/ownership and job argument/date representation live. Readiness is not full device/Matter/radio functionality; external UI, scheduler and host races are not eliminated. Source/test candidate only; no production VM operations or permission changes. No automatic restart, shutdown or restore. 


### December 31 Pacific — PR 165 deployed and refreshed

PR 165 merge d3f0ff81edd829970ed97d47add218efdb9a4b71, main push 53097468382, exact running image ghcr.io/brentclothier/homelab-mcp@sha256:8dfdeaf18c2af148f594f2d0e9a4a9f21d10556c1a57a1f086f392f533d9d2c3. All nine new synthetic lifecycle tests passed pre-merge; main publication passed. Owner-release job 57856 returned VERIFY_REQUIRED with job and target verified; independent 22:10 Pacific checks confirmed exact image, both connectors, 10 apps running, 3 pools online, 4 successful replications, 3 fresh root replica pairs, HA VM running unchanged PID, Core and Supervisor healthy, all 18 integrations loaded, zero HA repairs, fresh matching HA disk snapshot. Owner-finish returned COMPLETE. Action refresh exposes all three lifecycle actions; both stop/start preflight returned enabled=false, no confirmation, IMMUTABLE_BINDING_UNAVAILABLE. No lifecycle write or new permission. Investigate actual installed API GUID/locked/read-only/size property shape versus native ZFS, not bypass or loosen immutable pin. Restore attestation remains uncommissioned.

Owner requests fewer manual pastes. New host-only candidate owner-release-review combines existing owner-release and owner-finish in one root terminal invocation after native verification, printing safe job/state before the existing external-review prompt. One paste, one deployment approval, one final review attestation; no fabricated automated external check. Supported independent authenticated review delivery remains unresolved; never turn read-only PCTX into a writer, expose a remote finish, or replace connector evidence with container status merely to remove the prompt. Existing commands remain recovery fallback. Pending/uncertain job does not enter finish; interrupted review retains receipt. New fixed root-local owner-ha-identity-check returns boolean-only comparisons of native ZFS GUID and default/explicit dataset query properties; no identity hashes, paths, mutations, or restore attestation. Candidate not installed; no image rebuild/Action refresh needed for this helper-only change. 


### HA lifecycle access-evidence correction

PR 166 host helper installed by owner, previous module retained, old/new credential checks passed. Owner-local identity probe verified VM UUID format, exact device mapping, stable running state, explicit dataset GUID matching native ZFS, volume type, writable flag and size. Default property query did not expose GUID; explicit property query did not report locked=False. The latter is unavailable positive evidence, not proof that the volume is locked. The combined owner-release-review path is installed but not yet live exercised.

Candidate lifecycle correction explicitly requests guid, readonly, volsize, encryption and keystatus together for the exact fixed zvol. Requires affirmative encryption=off plus keystatus=none (or ZFS not-applicable display marker), or a recognized AES cipher plus keystatus=available, following OpenZFS zfsprops(7). Reject explicit locked=True, contradictory encryption/key flags, unknown or missing required native properties, and nonboolean non-null middleware flags; absence of the computed locked field alone is never proof of unlock. Identity pin formula, readonly requirement, exact device binding, prior receipt and all execution/recovery gates unchanged. Preflight reports binding_verified separately from identity_bound and ZVOL_ACCESS_UNVERIFIED when positive encryption/access evidence fails. Installed API encryption/keystatus serialization and actual access status still require live validation; no fallback to inferred access from VM running or name. No pin configuration, no lifecycle enablement, no restore or VM operation. Candidate requires reviewed image deployment; action names and parameters unchanged, no refresh expected unless approved action exposure changes. Use installed combined owner-release-review on the next approved release; native job result must be followed by independent external checks before owner confirms review.


### December 31 Pacific — single-paste workflow live and confirmed HA property schema

PR 167 merge 4b885a450dc0dcaa3f18e9eb7efcc44a6aca8db9, main push 53100683745, exact deployed image ghcr.io/brentclothier/homelab-mcp@sha256:e15ffc54736892b12b8299ba02dc5b34cd678d7efea596eb3aaac0d4e11e0fd4. Owner-release-review job 57937 native/target verified, receipt COMPLETE using one paste and two typed confirmations. Owner entered final review confirmation before independent connector checks; actual independent checks performed afterward at 22:45 Pacific passed (exact image/tunnel, both connectors, 3 pools online, 10 apps running, 4 successful replications, 3 fresh root replica pairs, same HA VM PID, Core/Supervisor healthy, 18 integrations loaded, zero repairs, fresh matching HA replica). This is a procedural sequencing discrepancy, not proof of review before confirmation. Future releases leave prompt open until checks pass. No action refresh needed. Both lifecycle preflights correctly disabled, ZVOL_ACCESS_UNVERIFIED.

Owner provided exact root-local read-only installed API comparison: default query omitted encryption and keystatus but reported encrypted=false, key_loaded=false, locked=false; explicit guid/readonly/volsize/encryption/keystatus query omitted encryption but returned the same three explicit booleans plus keystatus.rawvalue=none; native ZFS independently reported encryption=off, keystatus=-, readonly=off. The initial narrow property selection without keystatus did not report locked=False. Thus PR 167's raw encryption requirement cannot match the actual unencrypted middleware representation. Candidate correction accepts omitted (not present malformed) encryption only with all three explicit false flags AND not-applicable raw keystatus, preserving GUID, writable state and all other gates. Reject missing/null/wrong-type flags, contradictory state, and unknown key evidence. Existing explicit native-property path retained; contradictory loaded=true for encryption=off now also rejected. Regression binding fixture uses the observed schema with synthetic identities. Root-local comparison is not proof the MCP account sees equivalent flags; verify read-only binding after release. Private pin, isolated restore, actual stopped-state shape, receipt storage and lifecycle execution remain uncommissioned. No production change from this candidate.

### December 31 Pacific — PR 168 deployed; isolated HA disk boot rehearsal passed

PR 168 merge d39d04e6955678ab701ba600b25cf0407b3ed399, main push 53102942340, image ghcr.io/brentclothier/homelab-mcp@sha256:10bb39e4f9d202b800e2cb13e4a3fd26705a54154b1384043192cf6b313fca8f, owner-release-review native job 58004 COMPLETE. Independent connector checks afterward confirmed exact image, unchanged tunnel, pools/apps/replicas and HA health; owner final confirmation preceded independent checks again, not verified pre-confirmation review. Both lifecycle preflights binding_verified=true, enabled=false, identity_bound=false, isolated_recovery_attested=false; COMMISSIONING_REQUIRED. No action refresh. Actual recovered test VM stop state STOPPED/pid null/domain SHUTOFF, start response null confirmed in owner-local rehearsal; not production lifecycle execution or native vm.stop job proof. See storage_backups/operations for recovery scope. Before enabling review durable receipt ownership/mount, pending outcome reconciliation, recovery start if backup expires after a stop, actual native stop job matching, and explicit private identity/recovery binding. Full guest archive restore not verified; no silent relaxation of recovery scope or unsupported integration acceptance. No automatic lifecycle or cleanup.
