# Operations, Safety Rules, and Known Issues

## High-level operating rules

1. Prefer declarative changes in Git over one-off manual changes.
2. Prefer Semaphore for controlled writes.
3. Query live state before making assumptions about runtime status.
4. Do not expose arbitrary shell, SSH, or Docker-socket access to ChatGPT.
5. Never commit secrets to this repository.
6. Do not treat a successful API response as proof of an asynchronous deployment; verify final state.
7. Treat Git/IaC as the target source of truth for reproducible infrastructure.
8. Preserve the former NFS LXC backing dataset on TrueNAS as the authoritative user-data tier; infrastructure reproducibility does not replace data backup.
9. Treat "running" as process or guest state, not proof that an application is healthy; verify the service-level health signal that matters.
10. Treat backup configuration and successful backup/restore evidence separately.
11. Do not delete an unknown guest merely because its purpose or current state is unclear.
12. Do not hardcode volatile telemetry, utilization, availability, or prices into durable KB guidance.

## Portainer incident and lesson

A previous Portainer redeploy path on an older server version resulted in stack environment metadata being lost. A subsequent generic stack update also converted the HomeLab MCP stack away from its original Git-backed representation.

The recovery led to several permanent rules:

- do not send an empty Env array as a repair strategy;
- use the dedicated Git-redeploy endpoint only for eligible Git stacks;
- fail closed on untested Portainer versions;
- compare environment metadata and Git identity before/after;
- never have `homelab-mcp` redeploy itself through the tunnel it is currently serving.

Portainer server and active agents were subsequently updated to 2.45.1 and the guarded path was successfully tested against `family-archive`.

## Current transition goal

The HomeLab is consolidating onto native TrueNAS Apps with Git-backed definitions and bounded MCP/Semaphore automation where useful. The owner no longer intends to maintain HomeLab OpenTofu or a long-term Proxmox cluster.

The practical target is:

```text
GitHub definitions -> Semaphore/Codex validation -> controlled deployment
                                      |
                                      +-> live-state verification
```

Replace legacy Portainer stacks with reproducible TrueNAS Apps incrementally. Secrets and mutable application data must stay outside the public repository.

## Confirmed intentional service exceptions (November 21, 2026)

- Legacy Mealie source LXC is intentionally stopped following native TrueNAS installation and verified data restore. The replacement is running; SSO still requires troubleshooting. Do not restart the source or delete recovery data.

## Current known issues / cleanup candidates

- `homelab-mcp` remains editor-managed in Portainer. Its Compose source is still in Git, but restoring a clean Git-backed Portainer association is a future housekeeping task.
- Paperless LXC 103 has been retired and removed from Proxmox. Stale Portainer endpoint/stack metadata may remain until it is deleted from Portainer.
- Orphaned Portainer Compose records may be removed through `portainer_delete_orphaned_stack` only after an exact-name confirmation and a successful collision-free preflight on a live cleanup environment. The action is version-locked to tested Portainer 2.45.x behavior and is not a general live-stack delete.
- Some workloads are historical/manual Portainer stacks rather than Git-backed stacks.
- Family Archive was deleted by the owner; do not recreate it without request.
- Humboldt development is paused until consolidation and the native S3 decision. Preserve irreplaceable data; reingest reproducible public-source data when resumed.
- The imported TrueNAS dataset is authoritative; selected files have independent backup, but full media and consistent database coverage remain incomplete.
- Old PBS backup disk was repurposed by explicit owner decision; verify remaining dependencies before removing legacy services.
- The Home Assistant VMs are intentionally stopped pending a later rebuild; their stopped state is not a cleanup signal.
- Older guests with IDs `109` and `111` have not been confirmed stale. Preserve them until ownership, data value, and purpose are established.
- Hardware and pool import are complete; remaining work is application migration, protection and control-plane consolidation.

## Current monitoring and migration priorities

Health Watch runs every six hours, read-only; notify on meaningful new/worsening or resolved exceptions, consolidate nonurgent warnings daily, suppress routine healthy reports, recognize intentional outages, and report monitoring failures. No automatic remediation. Prefer native reporting before adding Prometheus/Grafana. Follow the revised consolidation roadmap below. Check live dependencies before retiring hosts.

## Change-risk model

Classify a proposed operation mentally before executing:

- **read-only:** inspect health, logs, config metadata;
- **reversible:** restart/redeploy an application with preserved persistence;
- **infrastructure-changing:** create/delete VM, modify storage/network, apply IaC;
- **destructive:** delete volumes, data, backups, credentials, or state.

The higher the class, the more explicit the verification and rollback plan should be.

## Verification semantics

Use live APIs for runtime state and this KB for intent and history. Interpret
both narrowly:

- a running guest or container does not establish application health;
- a configured backup job does not establish recent success or restorability;
- a healthy Humboldt API does not establish ingestion freshness; inspect source
  timestamps and ingestion-run audit records;
- high allocated memory does not establish host pressure; inspect actual demand,
  contention, and workload intent;
- transient telemetry and market prices belong in dated analysis, not durable
  inventory or policy.

## Proxmox-to-TrueNAS migration safety

Use [truenas-migration.md](truenas-migration.md) for stage gates and known NFS data layout. Preserve the four-drive ZFS pool, make independent backups of high-value data, and do not mistake ZFS redundancy or snapshots for off-pool backup. The NFS data was hosted inside a Proxmox LXC root filesystem dataset, so import is not equivalent to exposing an identical NFS server. Check filesystem paths, UID/GID and ACL behavior, containers, NFS consumers and secrets separately. Avoid upgrading ZFS feature flags until rollback is ruled out.

Check migrations with guest config, task status and task logs, destination disk volume ownership and service-level checks. Migration task acceptance, a moving lock, or a running VM alone does not establish success. Do not delete Proxmox source volumes or retire PBS without tested recovery.

## RomM upgrade discipline

For each upgrade, compare the actual running application and database versions
with the declared Compose source and the target release notes. A floating
`latest` tag is not a version record. The
[RomM Compose definition](../../stacks/romm/docker-compose.mariadb-slow-start.yml)
currently uses `rommapp/romm:latest` and `mariadb:latest`; a whole-stack image pull
can therefore change both. Keep application and database upgrades separately
reviewed and scoped. Prefer explicit tested versions or digests when an authorized
source change is made; documentation work alone does not authorize changing them.

Before a data-migrating upgrade, verify a recent consistent database backup,
assets/configuration coverage, separately protected ROM source files, and a
usable recovery plan. Follow the official
[RomM backup and restore guide](https://docs.romm.app/latest/install/backup-and-restore/).
A live copy of database files may be inconsistent; use a supported logical dump,
consistent snapshot, or appropriately stopped workload. An application-image
downgrade alone does not undo a database migration.

Read the exact release's first-start guidance and inspect progress rather than
restarting a slow migration. For the
[5.4.0 release](https://github.com/rommapp/romm/releases/tag/5.4.0), allow roughly
15–20 minutes for the initial migration and do not restart while it runs. This
release also requires explicit origins for cross-origin browser clients using
credentials, and explicit trust for a reverse proxy whose address falls outside
loopback/private ranges. Apply those configuration reviews only when relevant to
the deployment; do not broaden trust or change security settings automatically.

### Dated upgrade outcome: October 19, 2026 (Pacific)

The owner reported completing the RomM update and confirmed it works. A read-only
Portainer check at 19:39 PDT (02:39 UTC October 20) found RomM running with image
version `5.4.0`; its revision `68f71259f7c6de39fbeedff9cc9ac114c18ee250` matches the
official release tag. MariaDB still reported `13.0.2`, the same version seen before
the update, and passed its configured Docker health check. RomM itself had no
Docker health check, so the owner's functional confirmation is distinct from the
container-state verification. Recent backup success and restorability were not
verified. This is a historical outcome, not current telemetry or a pending upgrade;
re-query live state for future decisions. The assistant performed no deployment,
restart, or configuration change during this review.

### RomM migration outcome (November 28, 2026)
RomM and MariaDB now run as a native TrueNAS custom app (PR #35), pinned to the observed source digests. The incomplete MariaDB system-schema upgrade was repaired in an isolated copy, never the source; a fresh logical restore passed. Owner reported application looks good and Tailscale access configured; full playback/save round trip not independently verified. The old source VM is stopped, not deleted. Do not restart it while the replacement writes the shared library. Do not repeat physical recovery or deploy a second instance. Next: verify recurring logical backups and replication, then follow the revised consolidation roadmap below; retain control plane until replacement connectivity is validated.


## Current consolidation roadmap (owner decision, November 29, 2026)

This supersedes earlier ordering and HomeLab MinIO/OpenTofu preservation requirements, not recovery safeguards. TrueNAS is the independent always-on storage, application and management host. Convert the gaming host to bare-metal Linux Mint for on-demand GPU workloads and Wake-on-LAN. Keep the NAS operational when the workstation is off.

1. Finish Mealie: native installation and SQLite-to-PostgreSQL restore passed; verify SSO, account identity and administrator access, media, password fallback, logical backups and isolated restore. The email_verified claim is the current blocker.
2. Authentik native catalog migration and isolated PostgreSQL 18 restore passed; owner login works. Verify scheduled backups, independent replication and each OIDC client. Retain the stopped predecessor at least seven days and until all recovery gates pass.
3. Verify recurring backups, actual playback/transcode, library and save round trips for the migrated applications. Defer RomM MariaDB-to-PostgreSQL conversion until a supported migration strategy exists; the existing service is valuable and must not be disrupted.
4. Identify authoritative Home Assistant and legacy proxy dependencies. Do not start obsolete instances. Migrate only necessary workloads; the owner may defer a Home Assistant rebuild.
5. Move MCP and the outbound tunnel to TrueNAS with pinned definitions, private configuration, verified client access and independent recovery. Never self-redeploy the active MCP/tunnel. Keep the old management VM and necessary legacy services until replacement access is proven.
6. Resolve Portainer, Ansible, NFS and proxy dependencies. Owner does not require HomeLab MinIO objects or OpenTofu state preservation, and does not plan to retain Proxmox1 after retiring the gaming host. This is a planning decision, not permission to erase disks or delete data. Keep Humboldt project data, configuration and isolated state separate; development remains paused.
7. Transfer and verify Linux Mint personal files, game libraries/saves, configuration and separately attached physical storage (not covered by VM backup). Verify disk identities, source dependencies, independent copies and temporary quorum while retiring hosts. Explicit authorization for destructive operations; securely erase any hardware before transfer to another person.
8. After data transfer, update gaming motherboard BIOS using verified vendor guidance, Intel defaults and recovery precautions; configure Wake-on-LAN and install bare-metal Linux Mint. Verify stability, GPU drivers and shutdown/wake behavior. Consider bounded wake and graceful shutdown tools only after testing.
9. Revisit Humboldt and native S3 separately when consolidation is finished. Verify compatibility and recovery before choosing a replacement; no production prerelease upgrade just for S3.

### Current identity and network exception

Owner accepted the temporary Tailscale Serve all-interface override, with verified TLS connectivity from Mealie and a persistent UniFi local DNS record. It weakens the interface-level network boundary for every Serve listener; no public Funnel was shown in the inspected Serve status, but WAN forwarding, LAN/VLAN isolation and non-tailnet reachability remain unaudited. Review these before treating the exception as a permanent security baseline. Revert the override or use a narrowly scoped internal relay if required. Do not disable TLS or email verification to troubleshoot OIDC. Preserve provider credentials and existing users; use bounded diagnostics and compare actual claims, not guessed settings.

### Remaining protection and retirement gates

Retain original sources and independent archives until replacement function and recovery pass. Disable one-time create opt-ins after use; preserve normal read access. Preserve authoritative legacy dataset and audit clients before retiring NFS. Maintain six-hour read-only Health Watch, distinguish intentional stops from outages, and verify live quorum before changes. Unknown guest records are not confirmed stale. Neither owner abandonment of HomeLab OpenTofu nor eventual Proxmox retirement authorizes unreviewed deletion.

### Native control-plane milestone (November 29, 2026)
Roadmap step 5 operationally complete: MCP and outbound tunnel now run natively on TrueNAS, pinned, with the existing connector identity; all seven integrations passed after cutover. Original containers observed stopped, not deleted. Existing controlled-write scopes restored, one-time create opt-ins disabled, and UniFi syslog ingestion verified after LAN-only listener and destination change. Encrypted recovery archive independently copied and verified; SQLite integrity passed. New dataset hourly snapshot and daily replication coverage is configured recursively, first actual destination replication still pending. LAN source filtering and encryption at rest not independently audited. Keep independent owner administration and rollback; never self-redeploy. Next investigate legacy Portainer, Ansible, proxy and authoritative Home Assistant dependencies, then gaming workstation files and disk retirement gates. No destructive action authorized.

## Independence test and workstation roadmap (November 29, 2026)
Supersedes pending MCP cutover and Mealie login items: owner confirmed Mealie OIDC login; native MCP/tunnel migrated. Owner powered off Proxmox3 after successful BIOS/ME update and BIOS WoL setup, and staged Linux Mint Cinnamon ISO on independent KVM. TrueNAS LAN/tailnet UI remained reachable. MCP lost TrueNAS API because old proxy DNS pointed to unreachable legacy endpoint. Owner added separate tailnet Serve HTTPS listener forwarding to local NAS HTTP, verified TLS, HTTP 200 and WebSocket 101 from MCP, changed private TRUENAS_URL with rollback copy and manually redeployed pinned app. Authenticated system/apps/alerts/shares/pools plus Semaphore and UniFi reads passed. Nine intended apps running; stopped predecessor Authentik expected; both pools healthy, no warning/critical alerts; Personal SMB enabled. Runtime/API checks do not establish application functionality, transfer completeness, backup recovery or all integration independence. Review Serve exposure and persistence.

Remaining work:
- Verify personal files and game saves from both workstation disks, SMB client access/protection and scheduled logical backups/replication.
- Owner selected both existing 1 TB NVMe drives (owner-corrected December 9, 2026) for separate mirrored TrueNAS apps/VM pool; owner does not require old contents of those two drives. Verify physical identities, slots/adapter fit and dependencies before explicit destructive authorization. Preserve existing SATA RAIDZ1 and other drives. No pool creation yet.
- Install Mint on identified former Proxmox boot SATA SSD after data verification; preserve other SATA drive. Verify ISO checksum, NVIDIA/Steam/Sunshine/Tailscale, persistent OS WoL and shutdown. Do not format by drive letter or apparent utilization.
- Fresh Home Assistant on NAS; retire legacy proxy, Portainer and Proxmox only after recovery/dependency gates.
- Owner prefers local Docker Sandboxes on Mint, not paid cloud or always-on NAS VM. Verify compatibility, KVM, licensing and isolation; Mint is unvalidated. Build reusable HomeLab Kit with synthetic fixtures, Git/CI and existing scoped MCP/Ansible production workflow. Create fixed-target Semaphore WoL and graceful shutdown runbooks with active gaming/job checks; verify actual shutdown and wake. Remote sandbox job submission/status is future work; no arbitrary execution or production secret mounts. No runbooks or sandbox deployed yet.

### Home Assistant OS initial deployment (November 30, 2026 Pacific)
Fresh HAOS 18.4 QCOW2 imported through TrueNAS 25.10.7 Virtual Machines wizard into a new dedicated zvol on the existing SSD pool (32 GiB requested). No old Proxmox volumes reused. VM homeassistant (ID 1) has 2 vCPUs, 4096 MiB RAM, autostart enabled; MCP confirmed RUNNING after owner started it. UEFI, no Secure Boot or TPM; VirtIO disk/NIC selected. Display bound to loopback; owner used serial shell with initial local root console to run ha network info. Guest obtained LAN DHCP IPv4, host and Supervisor internet true, IPv6 link-local only, and owner confirmed web access. No host network reconfiguration; NIC attached to physical LAN interface. Host-to-guest connectivity, multicast/IPv6 discovery and remote access method remain unverified; do not infer they work from guest internet. Defer bridge changes until owner has local recovery access. Do not open VNC publicly. Old Proxmox HA guests remain intentionally stopped, not cleanup candidates. New VM is intended always-on and should be monitored separately from legacy exceptions. No reinstall needed.
Next: complete onboarding if not already done, reserve DHCP address, verify secure remote access, configure integrations including Thread/Matter and Enphase, set up native HA backups plus independent copy/restore, and evaluate narrow read-only HA MCP integration. Physical radio attachment may require owner on-site. Later move VM to planned NVMe mirror with tested backup/recovery. Humboldt remains a distinct paused project to resume after consolidation; preserve its data and isolated state. No private addresses, MACs or secrets in this public KB.


### Home Assistant commissioning and monitoring (December 1, 2026)
Supersedes the November 30 onboarding to-do list: authoritative native HAOS VM is running; owner configured DHCP reservation, private Tailscale HTTPS access, daily encrypted 03:00 local automatic backups (seven local retained, dedicated NAS SMB destination), and native Enphase and UniFi Protect integrations. Manual backup succeeded; scheduled destination retention and restore remain unverified. Backup pool is on the same host, not an independent off-host recovery copy. Enphase Energy dashboard configured by owner and eleven approved sensor reads passed. Protect integration loaded; no claim of alarm safety or individual detector function. See model-access.md for verified PR #59/#60 monitoring and diagnostics.

Owner passed through Nabu Casa Connect ZBT-2 USB device to HAOS VM with qemu-xhci, installed OpenThread RCP firmware 2.7.2.0 and configured OTBR. Initially created HA Thread network, then imported existing Nest credentials from phone, selected existing network as preferred and moved HA border router onto it. Screenshots showed the association; original Nest border router was not discovered by HA. Owner reports existing Thread switches flashing and a SmartWings Matter blind failing after QR scan at joining HA. Do not assume previous controller membership or Thread fabric was lost. Preserve remotes/travel limits and existing fabrics. Do not reset multiple devices, remove existing Nest credentials, modify VLANs/bridges, or create competing Thread networks as speculative fixes. Use Matter multi-admin sharing when device remains commissioned. Check current phone credential sync and controller reachability, local Wi-Fi/Bluetooth, current logs and IPv6/mDNS; retry a single device and correlate timestamps. Prior log snapshot showed OTBR detach/attach signals with later attach; no matching commissioning-failure signal identified. Classified logs omit raw details; root cause and end-to-end commissioning remain unverified. A missing IPv6 default gateway alone does not establish local Thread failure. No private addresses, network names, device identifiers, datasets or credentials in public KB.


### Future work: Tailscale Funnel for friends and family (December 2, 2026)
- [ ] Trial clientless public HTTPS access to selected family-facing applications using the existing TrueNAS Tailscale container, rather than adding Cloudflare, purchasing a domain or running a second container initially.
- [ ] Inventory current Serve listeners and available Funnel ports before any change. Preserve private management access and never expose TrueNAS, Home Assistant, Semaphore, qBittorrent or MCP administration. Review tailnet Funnel grants, public exposure, origin isolation and rollback.
- [ ] Start with Audiobookshelf; verify application-level authentication, least-privilege guest accounts, playback and mobile-client compatibility from outside the tailnet. Evaluate RomM browsing and representative large-file downloads, then Mealie if useful. Funnel bandwidth is limited; measure real performance rather than assume a fixed cap or guaranteed transfer completion.
- [ ] Evaluate native Authentik OIDC for family-facing services. Public clients must be able to reach the identity issuer; preserve existing private clients and issuer/redirect settings, review public authentication and admin exposure separately, and test before migrating identity endpoints.
Owner prefers staying with Tailscale and avoiding additional recurring costs or client installation for guests. This is a backlog item, not authorization to enable public ingress. No Funnel deployment or port allocation has been performed.


### December 7–9, 2026: consolidation checkpoint

Owner confirmed RomM 5.5.1 works after the reviewed application-only maintenance upgrade. Matter/Thread troubleshooting is explicitly on hold; preserve existing fabrics, credentials and radio configuration. Primary NAS apps and management remain independent of the gaming workstation. The two planned NVMe drives are 1 TB each, giving approximately 1 TB nominal mirrored capacity, not 2 TB. Retain the separate mirror plan; no hardware move or pool creation verified yet. Finish recovery verification before migrating apps/VMs; preserve the existing SATA RAIDZ1 pool and independent backup disk. See storage-backups.md for the revised daily snapshot policy and successful Personal replication. Evaluate TrueNAS 27 WebShare, Data MCP, TrueSearch and S3 separately after migration/recovery and API compatibility review; do not replace the infrastructure MCP with a file-access MCP or enable new pool features during the rollback window. No OS upgrade or new feature deployment authorized by this note.

## December 10, 2026: current operating checkpoint (supersedes earlier plans)

TrueNAS 27.0.0 Early Adopter is now the primary always-on platform. Owner installed two Samsung 980 PRO 2 TB NVMe SSDs; both detected after reseating. The separate mirror has not been created; nominal mirror capacity is 2 TB, not 1 TB or 4 TB. The existing SATA RAIDZ1 pool and independent USB backup pool reported ONLINE after reconnecting the accidentally disconnected backup SSD and rebooting. Preserve recovery sources and do not upgrade ZFS feature flags during rollback window. Recheck residual alerts and SMB/backup accessibility. RomM 5.5.2 upgrade succeeded (PR #74); owner verified application access. All nine native apps reported RUNNING after PR #75 deployment. HA is the authoritative always-on VM; Matter/Thread work deferred.

The gaming/on-demand compute workstation has been converted to bare-metal Linux Mint Cinnamon, Intel Core i7-13700KF, RTX 3060 Ti 8 GB, 32 GB DDR5, two 1 TB SATA SSDs. Owner explicitly reinstalled OS on one SSD; second SSD/game library retained. Do not wipe the second disk or delete Proton compatdata without verified saves. Owner confirmed WARHAMMER III running with Proton, 1440p60 Sunshine/Moonlight LAN streaming, Tailscale streaming over home Wi-Fi, local wake from full shutdown and automatic desktop login. H.264 hardware decoding worked on laptop; HEVC selection failed there. Thor pairing and offsite streaming remain untested. Sunshine startup through reboot should be checked independently. Automatic desktop login deliberately trades physical access security for remote availability. Normally leave workstation powered off when unused; do not alert on intentional shutdown. Native Tailscale is installed; no public forwarding required. KVM remains a recovery path; manually paste its clean local HTTPS URL if initialization fails due to appended tracking parameters. Keep private addresses and credentials out of Git.

WebShare Foundation activated; owner verified local access and remote cellular access through an approved NAS-only Tailscale subnet route using the original trusted certificate URL. Personal SMB share switched to Multi-Protocol; WebShare uses same dataset; native file MCP deliberately disabled by owner. Do not enable file access MCP, broaden routes, or bypass TLS to solve access. WebShare was initially not auto-starting, then live service state confirmed RUNNING and enable=true. S3 service not yet configured; Humboldt rebuild is separate project, not authorized by gaming work. See project notes.

Remote power provisioning is complete: on December 10 PST owner physically verified shutdown and full boot after remote wake; post-boot Steam library persistence confirmed. Separate game SSD is permanently mounted at /mnt/games with SteamLibrary beneath it; preserve existing game and save data. See automation.md for exact guard/outcome semantics and remaining verification. Owner reports security cleanup completed; read-only preflight verified both runbooks after manual redeploy. Post-boot Moonlight/Tailscale checks and restricted SSH persistence remain open. Next: verify post-boot streaming and finish power reporting live verification during a future owner-authorized use; verify post-upgrade overnight backups and scheduled Sunday restore, actual Personal copy-out and HA emergency kit/restore; then design NVMe mirror migration. Owner prioritizes Humboldt public-records demo; rebuild from reviewed Git sources and private native storage, not legacy VM assumptions. Local AI Docker/Sandbox integration remains planned, not installed or verified. Do not presume old Proxmox guest identity or recovery status from missing API results.


## December 13, 2026: live storage and recovery checkpoint (Pacific)

TrueNAS 27.0.0 now has three ONLINE pools: existing four-drive SATA RAIDZ1, separate USB Backup pool, and the deployed two-drive Samsung 980 PRO 2 TB NVMe mirror (about 2 TB nominal, 1.75 TiB usable). Boot NVMe remains separate. S3 and WebShare report RUNNING and enabled at boot. S3 bucket configuration, permissions, client access, data placement and recovery are not verified; Humboldt remains a separate paused/rebuild project. Native personal-file MCP remains intentionally disabled. No NVMe snapshot or replication task appeared in the returned inventory. Establish coverage and tested recovery before moving persistent app data or the HAOS VM; preserve existing SATA and backup copies. Do not upgrade ZFS features or remove recovery sources solely because the mirror is online.

All four daily logical backup archives were fresh and metadata-verified Dec 13 (timestamps closely match the configured daily schedules); scheduled Personal and appdata replication and periodic snapshots report successful current runs. The first Sunday weekly logical restore cycle produced MEMORY_PREFLIGHT_BLOCKED markers for all four apps after the 07:00 run (07:04–07:16 PST); no archive was selected/tested in those attempts. Last successful isolated restore markers from Dec 9 remain verified. This is an actionable test-execution gap, NOT evidence of corrupted backups. Keep the 4 GiB memory preflight and 3 GiB container cap; investigate headroom or a safer scheduling/resource plan, with owner authorization before any retry or change. See storage-backups.md for evidence and snapshot trend. No maintenance or configuration change performed during this check.

### Native image update policy (December 16, 2026 Pacific)
Owner transitioned both ordinary custom applications to rolling stable application tags and series-limited databases: RomM latest with MariaDB 13.0, Semaphore latest with PostgreSQL 16-trixie. Live inventory verified all four declared references running; RomM catalog API and Semaphore's five Python templates remained accessible; credential-free task 18 passed with the expected runner marker. Owner inspected registry manifests: RomM candidate 5.5.2 matched former manifest, Semaphore candidate v2.20.26, DB candidates retained 13.0.2 and 16.16 but had different image configuration IDs. Actual deployed IDs still require owner verification. Empty Semaphore Inventory was expected (Python templates, not Ansible); private proxy and UI HTTP 200. No new inventory needed. Catalog apps remain catalog-managed; MCP and tunnel retain digest pins. No unattended pulls/upgrades. Mutable tags may advance during redeploy, not only an explicit update. Do not use historical fixed migration/create profiles to redeploy these apps; they intentionally fail closed on changed references. Image-only overlays record declared production tags, not complete private configuration or new bootstrap authorization.

## December 16, 2026 Pacific: NVMe pilot operational checkpoint

TrueNAS 27.0.1, two-drive 2 TB NVMe mirror; owner reports native Apps pool moved, not independently verified. Persistent qBittorrent configuration was moved from the SATA appdata leaf to NVMe/appdata/qbittorrent; the original downloads mount remains unchanged on SATA. PRs 80, 81, 86 and 87 implemented the fixed staged pilot and evidence checks. All eight preflight checks passed. Jobs 977 stop, 978 one-time local replication and 979 catalog update succeeded; snapshot GUID, unchanged-since-copy checks and root permissions passed before switch. Automatic start blocked on full configuration hash mismatch. Historical job values were unavailable; exact discrepancy remains unproven. Owner reviewed storage, private bind/ports, UID/GID and resources, manually started and confirmed UI looked good. Live container mounts match the intended two paths. PR 87 deployed and status confirms RUNNING, target_running=true, post_migration_backup_verified=false. No receipt rewrite, source deletion or automated start claim. Retain original dataset and snapshots; verify first post-switch replicated leaf, application data/function and recovery before further migrations or cleanup. Disable temporary pilot and qBittorrent admin opt-ins via owner-controlled redeploy, preserving unrelated permissions. Next candidate can be a small isolated app after recovery and mount/dependency review; each app requires its own profile, not arbitrary path substitution. Migrate MCP/control plane last, independently of its tunnel. Review cron/helper paths and database consistency for each move.

Owner verified running database image IDs before installing PR 85 restore scripts. December 16 owner-run weekly logical restore passed for all four apps (415 tables, 390664 rows in total); scheduled Sunday execution still unverified. See storage-backups.md. This supersedes older restore-gap status but not offsite/HA/Personal recovery gaps.

## December 18–19, 2026 Pacific: verified operational checkpoint

qBittorrent pilot closure: job 979 SWITCH SUCCESS, target RUNNING, post_migration_backup_verified=true on Dec 18; replication job 6587 SUCCESS, matched qBittorrent leaf at 04:15. Owner verified existing torrents and seeding; NVMe config and SATA downloads unchanged. Owner removed temporary app/snapshot admin scope and disabled pilot opt-in, redeployed; live pilot disabled. Effective admin allowlists not independently inspected. Preserve legacy source and snapshots; no actual restore tested. Next candidate Audiobookshelf config/metadata, with SQLite consistency and independent copy checks; retain media and podcasts on SATA. MCP last.

Authentik catalog patch 2026.11.0_1.3.78 to 2026.11.1_1.3.79: PR 91 fixed guarded Authentik patch workflow, preflight passed, owner retained credentials privately, backup job 8485 SUCCESS, patch job 8493 SUCCESS with four crash-consistent recovery snapshots, post-backup job 8506 SUCCESS, COMPLETE receipt with fresh archive and target running. PostgreSQL 18.7-trixie unchanged; target server/worker image verified. Owner reported UI looked good; individual dependent-app login and full recovery unverified. Preserve prior recovery points and receipt. No automatic retries, rollback, generic catalog writes or unattended upgrades.

Dec 18 owner-approved historical snapshot cleanup removed 4,305 SATA hourly snapshots only. Dec 19 all three replications succeeded and matched recent bases across all 31 source datasets. See storage-backups.md. Historical backlog remains and native retroactive expiration repair is unverified; no ongoing deletion authority. At Dec 19 08:55 PST all nine apps, HA VM/Core, three UniFi devices and five Protect sensors reported running/connected; no actionable system alerts, 20–35 C disks, SATA scrub zero errors. Gaming wake task 20 SUCCESS after owner request; task success not physical boot proof. Gaming host normally off when unused; Humboldt rebuild and AI sandbox not yet deployed. Sunday restore memory risk, offsite copies, actual Personal restore, HA emergency kit/decrypt/restore and current legacy copy verification remain priorities. No storage changes during assessment.

## December 20–21, 2026 Pacific: NVMe migration and SSO recovery

Audiobookshelf 2.39.0 catalog 1.6.29: PR 97 fixed staged migration; owner created parent and temporarily enabled exact app/source-snapshot scopes. All preflight checks passed; stop 16891, config copy 16892, metadata copy 16893, switch 16948, start 16950 SUCCESS. Live status target_running and post_migration_backup_verified true. Config and metadata now on NVMe; media/podcasts unchanged on SATA. Owner confirmed app access and subsequent SSO. Source retained; full restore untested. Owner removed temporary migration scopes and redeployed; live pilot disabled, exact effective allowlists not independently inspected.

SSO timeout: Authentik server/worker/database running and authenticated API worked; direct private HTTPS UI worked. RomM runtime still used legacy proxy issuer/callback. Verified TLS OIDC discovery from inside RomM using private Serve endpoint; added exact strict callback to existing provider, changed two private env settings and recreated only RomM after rendered config/image checks (no pull or database restart). Editing env file or saving unchanged app definition did not recreate it. RomM existing password-enabled admin had old issuer stored with OIDC identity; after fresh independent logical dump, owner performed narrow one-row conditional issuer-only repair preserving subject, account ID, password, role and data. Owner confirmed SSO. This is case-specific owner repair, not general supported account-linking procedure; never match solely by email, reset credentials, disable identity checks or reuse against another provider. Audiobookshelf owner updated existing OIDC issuer via UI discovery/auto-populate and registered strict web/mobile callbacks; owner confirmed SSO without SQL. Mealie already had correct issuer; owner confirmed SSO. Live provider reader verified only intended strict private Tailscale redirects remain, obsolete DuckDNS removed. Do not publish private URLs, usernames or secrets. Existing Serve all-interface exception remains subject to network audit; tailnet-only Serve status does not prove all LAN/WAN isolation. No Funnel enabled. Mobile playback/client and full restores remain untested. Post-repair backups verified; see storage-backups.md. Audiobookshelf major update not installed; catalog reported no upgrade, recheck release/catalog/client compatibility before separately approved upgrade.

## December 21, 2026: backup capability milestone

PRs 99–100 deployed and six fixed on-demand backup profiles live-tested COMPLETE: four logical database backups and two existing automatic snapshot/replication tasks. See automation, model-access and storage-backups for exact scopes, checks and evidence limits. Owner retains control of runtime enablement and each execution. No further MCP rebuild required for this docs checkpoint. Next priorities: reviewed guarded rolling app update execution (not implemented by this milestone), ZFS-aware restore memory assessment without weakening 4 GiB guard, recovery/offsite gaps, then suitable NVMe appdata migrations. Audiobookshelf 3.x deferred until official TrueNAS catalog update; no custom replacement. Permanent SQLite snapshot review code landed and CI passed, not production retested. No completed migration replay.

## December 21, 2026: next priorities after guarded updates and diagnostics

Supersedes earlier next-step list. PR 102 guarded Semaphore application-image execution pilot deployed, all actions exposed and read-only preflight correctly blocked; leave opt-in false until a genuine eligible update with verified recovery. No live write exercised. PRs 103–104 memory diagnostics deployed and live verified after correcting a sample-count bug and CI omission. Owner explicitly does not want more memory optimization, ARC tuning or schedule changes based on routine cache utilization. Retain actual restore admission safeguards; surface real pressure or failed/blocked restore, not normal ARC usage. Next: inspect RomM complete recovery coverage (legacy data binds and anonymous volume), design only bounded app-image updates when justified, then offsite/Personal recovery and HA emergency kit/restore, remaining safe NVMe appdata migrations. Read-only assessment first; no automatic restart, backup, upgrade, deletion, migration or permission changes. Audiobookshelf 3.x deferred until official catalog. See automation, model-access and storage-backups for evidence and gates.

## December 21, 2026 Pacific: catalog upgrade closeout
Owner performed four individual dashboard upgrades: Plex 1.3.32 (same upstream 1.43.6), Mealie 1.9.29 (3.33.0), Audiobookshelf 1.6.30 (3.0.0), Authentik 1.3.80 (2026.11.1). Live inventory confirmed all nine apps RUNNING and no pending catalog updates; Audiobookshelf NVMe config/metadata and Authentik/Mealie persistent mounts unchanged. Authentik guarded patch preflight did not accept the catalog-only revision; no bypass via MCP. Functional playback/SSO not independently tested. Preserve owner recovery snapshots and prior images; exact new stopped snapshots not independently verified. Resume RomM recovery assessment after post-update backups and restore reference reconciliation.

## Home Assistant recovery runbook (December 21, 2026 Pacific)

Scope: owner authorized documenting recovery and fixed read-only backup-file evidence. No production restore, VM move, radio change, network change or offsite project. Offsite protection explicitly deferred.

**VM baseline:** live inventory reports one TrueNAS HAOS VM, ID 1, 2 vCPUs, 4096 MiB RAM, autostart. HA Core 2026.12.1 RUNNING; Supervisor 2026.12.4 healthy/supported. A dedicated HA-named SATA zvol exists, outside the recursive appdata dataset; actual device attachment is not in the MCP VM projection. Initial deployment recorded HAOS 18.4 QCOW2, requested 32 GiB disk, UEFI without Secure Boot/TPM, VirtIO disk/NIC, physical LAN interface, DHCP, loopback-only display, and Connect ZBT-2 USB via qemu-xhci with OpenThread RCP firmware 2.7.2.0. Treat these historical device details as candidates for current owner verification, not as live config. Current network diagnostics report primary Ethernet connected, IPv6 ready with local addresses, host/Supervisor internet true; no proof of mDNS/Thread reachability. Matter app diagnostic failed on this check; do not interpret as an outage.

**Private recovery record:** owner should open TrueNAS VM details and Devices and securely record exact disk/zvol attachment and size, firmware/boot order, VirtIO models, NIC attachment/bridge and MAC, DHCP reservation/address, display/console config, USB selector/controller, and current HAOS version. Record current OTBR/Matter app versions and selected Thread network without exposing keys or fabric data. Keep private record and emergency kit outside the HA VM; no addresses, exact private device IDs, key contents or raw VM export in public GitHub.

**Recovery preparation:** choose the latest known-good encrypted HA-native backup from the independent SMB destination. Check its date, size, available archive list, included configuration/apps/data and matching emergency kit; retain older keys for older archives if encryption has changed. Owner must have previous HA login and local TrueNAS access. Preserve the original VM/zvol and all backups. HA-native backup does not guarantee full VM disk coverage or all external media/share directories. Do not use this procedure as authorization to overwrite production.

**Actual disaster recovery (owner-authorized only):** rebuild a compatible HAOS VM from official HAOS image using confirmed private configuration, adequate separate storage and safe console access. Keep the failed/original instance stopped and isolated; do not expose two active controllers to household devices. For onboarding restore, privately copy/upload the selected encrypted archive, choose intended restore components, supply its matching emergency key locally, allow Core/apps to finish reinstalling, and log in with credentials from backup time. Only in an actual cutover with original controller stopped, reconnect the original radio using its verified USB configuration and restore intended networking. Review any automatically restored network storage before enabling backup jobs; avoid overwriting the real backup destination. Do not reset radio/devices, regenerate Thread credentials, remove Nest fabrics, re-pair everything, change bridges or expose VNC as speculative troubleshooting.

**Verification after owner-authorized cutover:** Core/Supervisor and console login; check configuration, dashboards, integrations, app versions and logs; verify DHCP/IPv6/mDNS, ZBT-2 and OTBR, Matter fabric/device availability, one safe owner-observed device action, then selected automations, Enphase/Protect, Tailscale/remote access and fresh independent scheduled backup. Confirm restored key by downloading a new emergency kit privately; preserve originals until explicitly approved retirement. If validation fails, stop replacement before considering original restart; investigate without changing devices or fabrics. Never operate both instances simultaneously on the household network.

**Isolated rehearsal deferred:** if later approved, use separate scratch VM/disk, no radio or USB passthrough, no household LAN, production SMB, Tailscale, cloud integrations or automation reachability. Any required package download must use a separately reviewed isolated egress design with no paths to production devices/services or remote control channels. Do not boot restored HA until isolation is verified. Independent emergency-key/decryption test and full restore remain unverified; no claim of guaranteed Matter/Thread recovery. Official HA instructions: https://www.home-assistant.io/common-tasks/general/backups/ and https://www.home-assistant.io/more-info/backup-emergency-kit/.

### December 21, 2026: Personal recovery and next priorities

Personal storage-level restore from independent Backup/Personal to isolated NVMe scratch succeeded, matching snapshot GUID, 4.08 GiB, bidirectional checksum/metadata comparisons zero differences, native NFSv4 ACLs 1,376 checked zero mismatches/errors/skips. SMB client login/access not tested; do not expose a new share just for this rehearsal. Owner authorized exact scratch dataset cleanup after KB/skill update; cleanup completed by owner; Dec 23 paginated live inventory verifies scratch absent and original/replica Personal present. See storage-backups.md. HA destination metadata live verified after PR 112; owner emergency kit downloaded and decrypted backup opened, independent key/full VM restore remain open. Offsite explicitly deferred, no ARC tuning. Next prioritize suitable appdata migration to NVMe, exact app-by-app recovery gates and post-cutover replica verification; RomM smoke subsequently passed Dec 23; see current cutover checkpoint. No bypass. Preserve original datasets, snapshots and recovery bundles until separately approved retirement.

### December 22, 2026: Mealie operational on NVMe

Plex post-cutover nightly NVMe backup verified (Dec 22 04:15, job 21416 SUCCESS; profile preflight passed). Mealie v3.33.0 catalog 1.9.29 and PG18.7 unchanged, owner verified application works after switching exactly data and database host paths to /mnt/NVMe/appdata/mealie/{data,database}; live runtime mounts and both running containers verified. NLTK volume unchanged, no Authentik or networking changes. Owner encountered hostpath already exists UI validation; refreshing page resolved, exact cause unproven. Do not create/delete datasets to resolve this. Wrap pasted multiline shell scripts in bash heredoc because TrueNAS interactive zsh may execute comments as commands; after any failed write inspect partial state before retry. Keep automatic permissions/ACL settings unchanged after verifying native copy and ownership. PR 114 backup helper installed/tested by owner, independent archive metadata verified; NVMe post-cutover replica verified Dec 23 04:15 job 25092; all three replica datasets present and guarded preflight passed. Preserve original SATA rollback; if rollback after new writes, assess reconciliation and restore matching old helper, never silently discard new writes. RomM cutover subsequently completed Dec 23; Authentik and Semaphore selected appdata remain on SATA (live mount verification Dec 23); MCP last after these and RomM baseline gate. Do not lower guards or tune ARC. See storage-backups for exact evidence and pending verification.

### December 23, 2026: RomM cutover and next work
Owner edited existing custom app via native UI, retaining exact prior app and DB image digest pins, dependency health check and port; three appdata binds plus two raw env files now NVMe. Legacy parent library, assets and config remain SATA because overlapping storage layout; do not move separately without reviewed plan. Live app RUNNING, both containers running, exact configured pins and all six bind destinations verified; anonymous /romm volume still present. Owner reports RomM works; individual SSO/game/save tests not separately attested. Actual running image config IDs and MariaDB graceful shutdown not independently rechecked. Do not call this full app restore. Owner backup helper updated and fresh archive verified; see storage-backups. Preserve original SATA and independent recovery copies; after writes rollback requires reconciliation. Next verify Dec 24 04:15 NVMe replication baseline, adapt outdated RomM SATA-specific diagnostic/preflight to current split mounts and evidence without relaxing guards, then migrate Authentik and Semaphore separately and move MCP storage last (never self-redeploy; owner uses independent TrueNAS management and preserves tunnel identity). No deletion or additional writes authorized by documentation. Resume Humboldt separately. Owner reports boot NVMe adapter occupies short PCIe slot, both long slots free; HBA expansion planning only, no purchases, pool expansion or feature-flag upgrades approved. Current SATA RAIDZ1 and NVMe pool status OK, Backup FEAT_DISABLED; exact flags not exposed. Preserve rollback compatibility.

### December 23, 2026: verified remaining appdata and control-plane preparation
Live bind inventory corrects earlier erroneous claim that Authentik and Semaphore were already on NVMe. Both RUNNING: Authentik uses SATA authentik-catalog/{certs,media,templates,database}; database-test is not a live mount, preserve it; Semaphore uses SATA semaphore/{config,database}, including prepare service config. Latest archive metadata fresh, not new restore proof. Native apps installed on NVMe pool does not move explicit SATA hostpaths. Remaining sequence: verify RomM scheduled NVMe baseline, then Semaphore or Authentik one at a time with workload-specific recovery review, fresh logical dump, consistent stopped snapshots and independent replicas, exact data transfer, owner functional test and helper update, then post-cutover NVMe replica gate. No additional cutover or deletion authorized by this preparation. MCP live exact /data SATA bind, no tunnel mounts, parent/data/private datasets and independent SATA replicas present; NVMe target absent. Data root 100:101 mode 0755, private root 0:0 mode 0700, no root ACL; preserve actual metadata, not original template mode assumptions. MCP source total used including snapshots ~5.13 MiB, not actual transfer size. Owner-only future runbook in stacks/homelab-mcp-truenas/README.md. Do not use historical production manifest blindly: old digest, paths, flags and syslog settings. Preserve receipts, SQLite, all private env files and current effective config. No self-redeploy. PR 118 deployed; both containers recreated by TrueNAS, tunnel image unchanged, connectivity verified. Current RomM diagnostic 7/9 metadata checks pass; expected NVMe replica missing and replica env metadata unavailable until first scheduled backup. No full recovery claim.

### December 24, 2026 Pacific: six appdata cutovers, Semaphore recovery gate pending
RomM scheduled NVMe task 7 / replication 3 completed at 04:15, job 28773 SUCCESS; fresh NVMe preflight passed, RomM recovery metadata 9/9, independent PCTX configuration replica present. PR 129 adapted owner diagnostic and exact pinned smoke helper to split NVMe/SATA layout. Owner diagnostic passed, legacy selected-file metadata comparison clean (not full checksum), private capture readback and current effective env/image pins verified. Fresh isolated smoke passed: stable 20,077,223-byte archive, 46 tables/81,857 rows, restored database, loopback heartbeat, cleanup verified. No full app restore, OIDC/game/save verification, or legacy full-library checksum claim. Preserve private recovery bundle and original storage.
Audiobookshelf owner patch upgrade 3.0.0 to 3.0.1 (catalog 1.6.31) after exact NVMe config/metadata snapshots; live RUNNING and mounts unchanged. Independent copy of these special snapshots and owner playback/SSO not tested. Private TrueNAS HTTPS root redirect can incorrectly downgrade scheme; direct HTTPS /ui/ worked, no proxy/Funnel or security change. Snapshot allowlist expanded only to reviewed fixed datasets; protected Semaphore state action correctly refused, owner stopped and started native app instead.
Semaphore cold cutover complete: pre-cutover catalog-validated dump, clean PostgreSQL shutdown confirmed owner-side, separate guarded SATA snapshot/replication job 31084 SUCCESS. Source and independent replica GUIDs matched parent/config/database. Owner sent stopped original snapshots nonrecursively to absent NVMe datasets preserving native ACL properties (replica ACL properties differed), no force or overwrite. All three destination GUIDs and exact mounts, both leaf bidirectional checksum/metadata comparisons, 1,607 native NFSv4 ACL objects verified. Existing private app config changed only three hostpaths, exact prior images retained; live running services and mounts verified. PR 130 backup helper installed, fresh archive verified; owner-authorized runner smoke task 38 passed. PR 131 production MCP deployed, read-only rolling execution preflight responds, disabled and blocked. Do not repeat cutover. Retain original SATA and independent copies and reconcile post-cutover writes before rollback.
Next: December 25 scheduled 04:15 NVMe snapshot/replication, verify exact three Semaphore identities and fresh policy preflight (currently policy_verified/recent_replicated_baseline/minute_clear false; sole cause not proven). Investigate persistent mismatch without weakening guards or changing policy. Only then plan Authentik separately: fresh logical dump, consistent stopped snapshots, independent replica, exact transfer, SSO and local emergency login checks, helper adaptation and new NVMe replica. Original MCP storage last with independent console and existing tunnel identity. No standing cleanup, permissions, upgrades or ARC tuning. Preserve all original data and credentials privately; review any exposed credentials separately without blindly rotating encryption keys.
