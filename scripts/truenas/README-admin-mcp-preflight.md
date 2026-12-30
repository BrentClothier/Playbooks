# Independent administrative MCP preflight (candidate)

This phase is read-only, with no deployment or rollback command. The host helper
uses fixed local middleware and Docker read operations, never caller-provided
arguments, credentials, paths or shell commands. The client accepts only a fixed
boolean projection and a pinned SSH host key. No generic shell, Docker socket
mount, TrueNAS administrator credential or PCTX permission change.

Owner must review CI and exact merged blob before installing the host helper
in a root-owned non-writable-by-others private directory on Backup/system.
Run it from the independent native console first, with an outer timeout of
230 seconds and Python isolated mode. Do not change permissions or weaken
checks to make it pass. The initial checks verify saved service inventory and
pins, runtime identities and exact mounts, cached current image, healthy pools,
successful task 3 and fresh matching parent/data/private replica identities.
They do not verify complete effective configuration, private file contents,
archive restoration, a candidate release or rollback functionality.

Only after local review and separate owner authorization, provision a dedicated
noninteractive account homelab-mcp-preflight with a unique restricted key.
The host-side forced command and privilege boundary must permit only the exact
installed preflight helper, with no arguments, no forwarding, no shell access
and no ability for the account or Semaphore to modify the helper. Review the
actual TrueNAS account, SSH and privilege configuration before enabling this
path. Do not reuse backup or gaming keys. No account provisioning is implemented
in this PR. The owner must verify negative tests for alternate commands,
forwarding and helper modification before running a remote test.

A dedicated private Semaphore environment can then provide
HOMELAB_MCP_PREFLIGHT_HOST, HOMELAB_MCP_PREFLIGHT_HOST_KEY and
HOMELAB_MCP_PREFLIGHT_KEY_B64. Never commit or print these values. Configure
a fixed Python template pointing to scripts/truenas/semaphore_admin_mcp_preflight.py
with no argument, branch, inventory or execution overrides, no autorun and no
parallel runs. Verify exact reviewed checkout and project scope. No template
creation or execution is implemented here. A successful task verifies the
restricted read path only, not independent availability during an MCP outage.
The future deployment design needs exact release approval, private config
and recovery evidence, durable receipts, fencing, independent functional
verification and a separately reviewed rollback policy. No live writes or
rollback authorized by this preflight.
