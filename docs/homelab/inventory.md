# Logical Inventory

Reviewed December 24, 2026 (Pacific); dated operating context, not live telemetry.

| Role | Platform / lifecycle |
| --- | --- |
| Primary storage and compute | Bare-metal TrueNAS 27.0.1; i5-14400, ASRock B760M Pro-A/D4, 32 GB DDR4; four 2 TB Crucial BX500 SATA SSD RAIDZ1, separate 256 GB boot NVMe |
| Additional storage | Two Samsung 980 PRO 2 TB NVMe in separate ONLINE mirror; recursive snapshot/replication established; RomM post-cutover baseline verified; Semaphore baseline pending |
| Backup | Independent 1 TB USB SSD Backup pool; selected files, app data and logical database archives; not full media or offsite backup |
| Management | Native HomeLab MCP and outbound tunnel, Semaphore/PostgreSQL on TrueNAS; legacy Portainer/Proxmox visibility not proof of availability |
| Native apps | Plex, qBittorrent, Audiobookshelf, RomM 5.5.2, Authentik, Mealie, Tailscale, Semaphore, HomeLab MCP; all nine reported RUNNING Dec 24 morning; selected appdata migrated to NVMe for ABS/qBittorrent/Plex/Mealie/RomM/Semaphore (Semaphore cutover verified evening); Authentik and MCP appdata remain SATA; Semaphore independent NVMe replica gate pending; legacy RomM library/assets/config and ABS podcasts on SATA |
| Home automation | Native Home Assistant OS VM on TrueNAS; intended always-on; legacy guests intentionally stopped; Matter/Thread deferred |
| Network | UniFi Network/Protect; native Tailscale on NAS and gaming workstation; private KVM; no new public ingress |
| Personal files | SMB and WebShare on Personal dataset; WebShare auto-start verified; native file MCP deliberately disabled |
| Gaming and on-demand AI | Bare-metal Linux Mint Cinnamon; i7-13700KF, RTX 3060 Ti 8 GB, 32 GB DDR5, two 1 TB SATA SSDs; normally off; local WoL/auto-login/streaming and remote shutdown/wake owner verified |
| Humboldt | Native TrueNAS rebuild planned; old runtime owner-reported gone; native S3 service running/enabled; project buckets, DB and ingestion pipeline unverified |

Preserve remaining legacy data/recovery sources; verify actual guest identities and quorum before retirement or deletion. Do not assume old Proxmox host numbering maps to current workstation. The second gaming SSD was preserved; verify contents before any destructive changes. Family Archive and Paperless retired; do not recreate without request. See operations.md, automation.md and storage-backups.md for current gates and historical evidence. No self-redeployment of HomeLab MCP.
