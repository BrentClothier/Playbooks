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
- Humboldt will be rebuilt as a native Compose application from public sources; old database migration is not required.
- The imported TrueNAS dataset is authoritative; selected files have independent backup, but full media and consistent database coverage remain incomplete.
- Old PBS backup disk was repurposed by explicit owner decision; verify remaining dependencies before removing legacy services.
- The Home Assistant VMs are intentionally stopped pending a later rebuild; their stopped state is not a cleanup signal.
- Older guests with IDs `109` and `111` have not been confirmed stale. Preserve them until ownership, data value, and purpose are established.
- Hardware and pool import are complete; remaining work is application migration, protection and control-plane consolidation.

## Current monitoring and migration priorities

Health Watch runs every six hours, read-only; notify on meaningful new/worsening or resolved exceptions, consolidate nonurgent warnings daily, suppress routine healthy reports, recognize intentional outages, and report monitoring failures. No automatic remediation. Prefer native reporting before adding Prometheus/Grafana. Next: sample restore, appdata, fresh Semaphore, native app backups, control-plane migration, entertainment apps, Humboldt and Home Assistant. Check live dependencies before retiring hosts.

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
RomM and MariaDB now run as a native TrueNAS custom app (PR #35), pinned to the observed source digests. The incomplete MariaDB system-schema upgrade was repaired in an isolated copy, never the source; a fresh logical restore passed. Owner reported application looks good and Tailscale access configured; full playback/save round trip not independently verified. The old source VM is stopped, not deleted. Do not restart it while the replacement writes the shared library. Do not repeat physical recovery or deploy a second instance. Next: recurring logical backups, verify replication, then Home Assistant OS migration; retain control plane until replacement connectivity is validated.
