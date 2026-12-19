# HomeLab Knowledge Base

This directory is the durable operating context for the Clothier HomeLab.

It exists so humans, ChatGPT, Codex, Semaphore jobs, and other automation can understand not only **what exists**, but also **why it exists and how it is intended to be operated**.

## Scope

The knowledge base should contain:

- architecture and control-plane design;
- logical inventory and service purpose;
- automation boundaries and safety rules;
- storage and backup intent;
- known issues and cleanup candidates;
- important architectural decisions;
- project-specific operating notes.

The live systems remain authoritative for current runtime state. This knowledge base is authoritative for **intent, conventions, safety rules, migration goals, and historical decisions**.

## How models discover this KB

The HomeLab MCP advertises server-level instructions telling compatible clients/models to consult the KB when intent or history matters. It also exposes read-only `homelab_kb_index`, `homelab_kb_search`, and `homelab_kb_read` tools.

This avoids relying on conversational memory. The model can retrieve current KB content directly from this repository, while live MCP integrations remain the source of truth for current runtime state.

See [model-access.md](model-access.md) for the retrieval contract.

## Security rule

This repository is public. Do **not** store:

- passwords, tokens, API keys, private keys, or session material;
- exact private IP addresses unless intentionally public;
- MAC addresses, certificate fingerprints, tunnel credentials, or secret IDs;
- raw environment-variable values;
- detailed firewall rules or other information that materially increases attack surface.

Use logical hostnames and roles instead.

## Current control model

ChatGPT reaches the HomeLab through an outbound-only secure MCP tunnel. The MCP service exposes narrowly scoped integrations:

- **TrueNAS:** primary storage and application host; bounded diagnostics and backend-scoped dataset, snapshot, application lifecycle and reviewed application creation actions.
- **Proxmox:** transitional read-only infrastructure visibility.
- **Semaphore:** controlled execution of approved templates and fixed create-only provisioning actions.
- **Portainer:** Docker visibility, selected container actions, and guarded Git-backed stack redeploys.
- **UniFi:** network visibility and retained system-event telemetry.

Use native TrueNAS APIs for narrowly scoped administrative operations and Semaphore for approved repeatable automation. Discover live approved actions; deployment profiles and backend allowlists govern writes. Arbitrary shell or SSH execution is intentionally not exposed through MCP.

See [architecture.md](architecture.md), [automation.md](automation.md), and [operations.md](operations.md).

## Files

- [architecture.md](architecture.md) - system/control-plane design.
- [inventory.md](inventory.md) - logical infrastructure and services.
- [inventory.yaml](inventory.yaml) - machine-readable, public-safe inventory.
- [automation.md](automation.md) - Semaphore, Portainer, MCP, and future Codex usage.
- [storage-backups.md](storage-backups.md) - storage and backup intent.
- [operations.md](operations.md) - operating rules, known issues, and cleanup candidates.
- [truenas-migration.md](truenas-migration.md) - safe Proxmox-to-TrueNAS cutover gates, data and rollback checks.
- [model-access.md](model-access.md) - how AI clients should discover and use the KB.
- [projects/humboldt.md](projects/humboldt.md) - Humboldt data-platform project.
- [decisions/](decisions/) - architectural decision records.

## Maintenance model

Prefer small updates alongside infrastructure changes. Where practical, automation may refresh factual inventory, but generated data must remain public-safe and must never include secrets.

Current migration ordering and Authentik recovery gates: [operations.md](operations.md#revised-consolidation-roadmap-owner-decision-november-28-2026).

Last structured review: 2026-12-19. See the latest dated checkpoints in operations.md and storage-backups.md; earlier migration notes are history. TrueNAS 27.0.1 is primary; gaming workstation is bare-metal Mint with verified remote power templates. The qBittorrent migration and Authentik patch are complete at runtime, with recovery limits documented. Historical snapshot cleanup and subsequent replication verified; monitor retention, Sunday restore execution and remaining recovery gaps.
