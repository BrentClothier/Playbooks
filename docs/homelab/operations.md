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

The HomeLab is actively moving from manually configured workloads toward a reproducible Git/IaC model. ChatGPT, Semaphore, MCP, and future Codex jobs are intended to accelerate that migration.

The practical target is:

```text
GitHub definitions -> Semaphore/Codex validation -> controlled deployment
                                      |
                                      +-> live-state verification
```

Replace legacy Portainer stacks with reproducible TrueNAS Apps incrementally. Secrets and mutable application data must stay outside the public repository.

## Confirmed intentional service exceptions (November 21, 2026)

- Mealie was deliberately turned off by the owner. A stopped Mealie guest,
  container, or disconnected legacy Portainer endpoint is **not an unexpected
  outage**. Do not restart it or recommend incident response without a later
  instruction changing this intent. Recheck when explicitly requested.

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


## Revised consolidation roadmap (owner decision, November 28, 2026)

This section supersedes earlier migration ordering, not recovery or safety rules.
TrueNAS is the independent always-on storage, applications and management host.
Free the gaming Proxmox host for bare-metal Linux Mint, on-demand GPU workloads
and Wake-on-LAN. The NAS must remain operational while the workstation is off.
Prioritize this objective over optional application development.

1. Recover and migrate Authentik.
2. Recover and migrate Mealie.
3. Migrate the authoritative Home Assistant OS instance if needed for host
   retirement; otherwise defer until after the critical path. Never start
   obsolete or competing instances.
4. Migrate the HomeLab MCP service to pinned Git-backed native TrueNAS Compose.
5. Migrate the outbound secure tunnel, preserving connection identity and an
   independent recovery path. Validate from the client before retiring either
   source component; never self-redeploy the active MCP.
6. Resolve legacy proxy, Portainer, Ansible and management-VM dependencies;
   preserve MinIO objects, configuration and IAM privately in a recoverable
   format. Do not deploy another MinIO instance. Preserve personal workstation
   data and all necessary stopped-guest recovery sources.
7. Retire the gaming Proxmox host only after dependency tests, independent
   backups, disk identification and safe cluster membership/quorum resolution.
   Explicit owner authorization is required before destructive operations.
8. Install bare-metal Linux Mint, configure GPU drivers and Wake-on-LAN, and
   verify shutdown/wake behavior. Consider bounded wake, availability, GPU
   telemetry and graceful shutdown actions.
9. Evaluate native TrueNAS S3 when mature; verify Community Edition
   availability, licensing, compatibility, durability and restore behavior.
   Do not upgrade production to an unsuitable prerelease for S3 or WebShare.
10. Resume Humboldt Intelligence Platform after consolidation and the S3
    decision. Preserve project code, schemas, configuration, isolated IaC
    state and irreplaceable derived data; reingest reproducible public data
    when appropriate. Active development is paused.

### Authentik recovery gate

The existing Git-backed Authentik definition uses PostgreSQL 16 and Redis 7
with named volumes; the application tag is supplied privately at deployment.
Shared media/templates do not contain the authoritative database. A dated
November 28 inspection found the stack inactive and no Authentik containers
on its management host, while MCP and its tunnel were running. This is
historical evidence; verify live state before any change. Preserve the source
VM, original volumes, private environment and proxy configuration. Exact
source image digest and database integrity remain unverified.

Recover the database volume and private configuration without exposing
secrets. Inspect installed/cached image metadata and PostgreSQL major version,
create an independent physical archive from the quiescent source, and produce
a logical PostgreSQL dump from an isolated matching copy. Test restore and
validate identity objects, local emergency access, MFA and signing material.
Inventory existing OIDC/SAML/proxy clients and their issuer/redirect URLs;
legacy Mealie and RomM stack definitions contain OIDC settings but actual
active dependencies require verification. Keep native clients and API access
working. Keep the MCP independent of Authentik.

The native Community catalog is a candidate only after compatibility checks.
Authentik 2025.10 removed Redis, and upgrades must follow sequential supported
release steps. Avoid combining source recovery, application upgrade and
PostgreSQL upgrade. Use exact tested images and dedicated POSIX datasets;
prefer a reviewed custom Compose recovery deployment if catalog versions
cannot match. Protect private environment, media/templates, logical archives
and database restore procedures. Use private Tailscale Serve, not Funnel.
Retain original sources until replacement login, dependent apps, backup and
restore tests pass. Existing fixed deployment actions do not authorize
arbitrary Compose or access to named volumes; use reviewed fixed-purpose
recovery tooling and independently controlled deployment.

### Remaining protection and control-plane gates

The six migrated applications are not to be migrated again. Verify recurring
RomM logical dumps and first replication of RomM child datasets; scheduled
cron configuration alone is not evidence. Add bounded backup archive checks,
retention and tested production dump restores as needed. Consider offsite
protection and private control-plane recovery. Disable one-time create flags
after use without losing ordinary management. Preserve the authoritative legacy
dataset and independent recovery archives. Retire NFS only after client audit.
Continue six-hour read-only Health Watch with intentional outage exceptions.

Before retiring the gaming host, resolve remaining cluster membership: the
former NAS Proxmox member was still registered offline at the dated inspection.
Do not assume the remaining host will retain quorum. Unknown guest records
must be reconciled with ownership and backing storage, not deleted on status
alone. Confirm Home Assistant authority separately; absence from the TrueNAS VM
inventory does not establish where the authoritative instance runs.
