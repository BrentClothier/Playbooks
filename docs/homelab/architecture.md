# HomeLab Architecture

## Design goals

The HomeLab is optimized for:

1. useful self-hosted services;
2. infrastructure-as-code and repeatable automation;
3. minimal public exposure;
4. controlled ChatGPT-assisted operations;
5. preserving clear human control over state-changing actions.

## Current architecture (December 1, 2026)

Bare-metal TrueNAS 25.10.7 is the primary always-on storage and application host. The former proxmox2 system has been converted; its four-SSD RAIDZ1 pool was imported intact. Hardware selection is complete: Intel Core i5-14400, ASRock B760M Pro-A/D4, 32 GB DDR4, boot NVMe and four 2 TB SATA SSDs. The independent USB SSD is now the Backup pool. No additional hardware is required for current migration work.

Proxmox1 and Proxmox3 are transitional hosts; verify guests and quorum before retirement. Native MCP/tunnel cutover and independent TrueNAS API access have been verified; preserve recovery and legacy hosts until remaining dependency gates pass. Proxmox3 is intended to become bare-metal Linux Mint for gaming and on-demand compute. Fixed guest RAM allocation is not itself evidence of pressure.

## Application architecture

TrueNAS native catalog Apps and custom Compose replace Portainer-managed workloads incrementally. Git is the nonsecret declarative source; TrueNAS is the runtime controller and does not automatically synchronize Git changes. Pin tested versions, keep databases in persistent datasets, use separate secret storage, and verify backups and runtime health before retiring old services.

Semaphore, Plex, qBittorrent, Audiobookshelf, RomM, Authentik and Mealie have been migrated or installed on TrueNAS alongside Tailscale. Mealie data restore and owner OIDC login passed; scheduled backup and restore verification remain separate. Home Assistant OS is the authoritative always-on TrueNAS VM with native Supervisor apps, ZBT-2 Thread radio via USB passthrough, Matter, Enphase and UniFi Protect. Legacy Proxmox HA guests are intentionally stopped. Thread commissioning remains under investigation; see operations.md. Owner intends to retire all Nest devices and make Home Assistant with its ZBT-2 the independent Thread border router and Matter controller. Migrate one test blind first, preserve existing Thread credentials during transition, and retire Nest only after dependent devices are accounted for and working; do not assume changing the preferred network migrates devices. Family Archive was deleted by the owner. HomeLab MinIO and OpenTofu are no longer required; Humboldt is separate and paused. See operations.md for current retirement gates.

Tailscale is installed and trusted HTTPS through Serve was owner-verified; retain Nginx Proxy Manager/DuckDNS for local non-tailnet devices while evaluating dependencies. No Funnel for administration. Verify policies, key expiration, restart persistence and exposure separately.

## Automation/control plane

The preferred path for state changes is:

```text
ChatGPT
   |
Secure outbound MCP tunnel
   |
HomeLab MCP
   |
   +--> TrueNAS (read plus explicitly enabled fixed administration)
   +--> Proxmox (transitional read-only)
   +--> Portainer (guarded operations)
   +--> UniFi (visibility/telemetry)
   +--> Home Assistant (bounded monitoring and diagnostics)
   +--> Semaphore (approved automation)
                         |
                         +--> Ansible / operational playbooks
```

The tunnel is outbound-only from the HomeLab. The intent is to avoid exposing a general administrative endpoint to the public Internet.

## Source control

`BrentClothier/Playbooks` is the infrastructure repository. It contains:

- Ansible playbooks and inventories;
- OpenTofu configuration;
- Docker Compose stacks;
- HomeLab MCP source;
- this knowledge base.

Because the repository is public, infrastructure documentation must remain public-safe.

## Network layer

UniFi is the network control/telemetry platform. The MCP integration is intended for visibility and event analysis rather than unrestricted configuration.

Exact addressing and security-policy details are deliberately omitted from this public repository.

## Design principle

Live APIs answer **what is happening now**. Git answers **what we intend to deploy**. This knowledge base answers **why the environment is designed this way and what constraints automation must respect**.
