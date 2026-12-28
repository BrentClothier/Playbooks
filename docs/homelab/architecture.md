# HomeLab Architecture

## Design goals

The HomeLab is optimized for:

1. useful self-hosted services;
2. infrastructure-as-code and repeatable automation;
3. minimal public exposure;
4. controlled ChatGPT-assisted operations;
5. preserving clear human control over state-changing actions.

## Current architecture (December 28, 2026)

Bare-metal TrueNAS 27.0.1 (live verified Dec 23) is the primary always-on storage, application and control-plane host. Intel Core i5-14400, ASRock B760M Pro-A/D4, 32 GB DDR4, separate boot NVMe, four 2 TB SATA SSD RAIDZ1, independent USB Backup pool. Two 2 TB Samsung 980 PRO NVMe SSDs form the separate ONLINE mirror. Recursive NVMe appdata snapshot task 7 and replication 3 to independent Backup are established; Mealie, RomM, Semaphore and Authentik post-cutover baselines verified; original MCP post-cutover baseline verified Dec 28. Backup is a single 1 TB USB SSD, not a complete media or offsite copy. S3 and WebShare services report running/enabled; S3 bucket/client/recovery verification remains pending. Preserve existing pools, recovery copies and boot rollback; verify storage recovery gates before migration.

The gaming/on-demand compute host now runs bare-metal Linux Mint Cinnamon with i7-13700KF, RTX 3060 Ti 8 GB and 32 GB DDR5. Owner verified local WoL, automatic desktop login and Sunshine/Moonlight gaming over LAN and home Tailscale Wi-Fi. Normally off when unused. Remote Semaphore power provisioning owner-tested (shutdown, wake, boot and library persistence); see automation.md for remaining reporting/persistence checks. Local AI Docker/Sandboxes planned, not deployed. No current Proxmox cluster assumed; verify legacy dependencies/quorum before any retirement or cleanup. Native MCP and Semaphore remain independent of gaming power state.

## Application architecture

TrueNAS native catalog Apps and custom Compose replace Portainer-managed workloads incrementally. Git is the nonsecret declarative source; TrueNAS is the runtime controller and does not automatically synchronize Git changes. Pin tested versions, keep databases in persistent datasets, use separate secret storage, and verify backups and runtime health before retiring old services.

Semaphore, Plex, qBittorrent, Audiobookshelf, RomM, Authentik and Mealie have been migrated or installed on TrueNAS alongside Tailscale and the original administrative MCP. All eight selected appdata cutovers (ABS, qBittorrent, Plex, Mealie, RomM, Semaphore, Authentik and original MCP) are operational on NVMe as of Dec 27; bulk media, downloads, podcasts and RomM legacy library/assets/config remain on SATA. Original MCP NVMe replica gate passed Dec 28. Separate read-only PCTX now runs as native homelab-pctx, with distinct tunnel, restricted networks and retained standalone rollback. Home Assistant OS is the authoritative always-on TrueNAS VM with native Supervisor apps, ZBT-2 Thread radio via USB passthrough, Matter, Enphase and UniFi Protect. Legacy Proxmox HA guests are intentionally stopped. Thread commissioning remains under investigation; see operations.md. Owner intends to retire all Nest devices and make Home Assistant with its ZBT-2 the independent Thread border router and Matter controller. Migrate one test blind first, preserve existing Thread credentials during transition, and retire Nest only after dependent devices are accounted for and working; do not assume changing the preferred network migrates devices. Family Archive was deleted by the owner. HomeLab MinIO and OpenTofu are no longer required; Humboldt is separate and paused. See operations.md for current retirement gates.

Tailscale is installed and trusted HTTPS through Serve was owner-verified; private Serve is the current SSO route; obsolete DuckDNS provider callbacks removed. Verify any remaining legacy proxy dependencies rather than assuming they are required or retired. No Funnel for administration. Verify policies, key expiration, restart persistence and exposure separately.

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

### December 27 follow-up
HAOS currently uses a physical-interface NIC attachment with no host bridge reported. Direct guest-to-host LAN SMB failed with CIFS error 113; macvtap isolation is consistent with configuration, not independently confirmed in runtime XML. Retain the working private Tailscale SMB route. Any bridge redesign requires separate owner maintenance, console recovery and HA/Matter/Thread verification.

### December 28 — native control-plane consolidation
Both control paths are now independent native TrueNAS custom apps: homelab-mcp (administrative service and its tunnel) and homelab-pctx (gateway/PCTX, fixed read-only diagnostics and separate tunnel). All ten native apps reported RUNNING, three pools ONLINE, no active warning/critical alerts at 08:32 Pacific. Eight selected NVMe storage migrations have passed scheduled replication. PCTX retains separate internal execution/ingress networks and distinct diagnostic NAS-read and tunnel-egress bridges. No published PCTX ports or host mounts, no credential/permission/image changes. Retain stopped standalone pilot and private recovery files; new configuration's first scheduled replica is pending Dec 29 04:15. Targeted isolation tests passed, not exhaustive security assurance. Do not combine the administrative and diagnostic lifecycles or expand access merely to consolidate.
