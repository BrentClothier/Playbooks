# PCTX isolated compatibility pilot

December 23, 2026: owner approved separate HomeLab and Humboldt PCTX
instances, with HomeLab responsiveness prioritized. This stage is only a
synthetic GitHub-hosted CI compatibility experiment, not a production
image or Compose deployment.

The official v1.0.0 Linux x86_64 release archive is downloaded and checked
against its GitHub release asset SHA-256. See
https://github.com/portofcontext/pctx/releases/tag/v1.0.0 and the exact
v1.0.0 source/docs. The base digest and installed FastMCP/MCP versions
are reported in CI; transitive dependencies are not fully locked. No
production package is published. The disposable container has no external
network, no host mounts, no privileges or credentials. Local HTTP
connects a synthetic FastMCP fixture, PCTX and a test client. The test
checks catalog discovery, details, two calls through one TypeScript
execution, and a compact result. Result text bytes and execution time
are synthetic measurements, not real token counts or production load.

## Production boundaries and next gates

* Preserve the existing directly connected HomeLab MCP and its active
  tunnel. No production redeploy, credential copying, refresh or
  network attachment in this PR. Existing RomM post-cutover NVMe
  replica gate is separate; verify the scheduled Dec 24 04:15 Pacific
  replication before continuing planned storage migrations. Authentik
  and Semaphore storage moves precede control-plane storage migration.
* Review the pinned PCTX release security and dependency inventory.
  Catalog disclosure is not authorization. In v1.0.0 service.rs,
  tool-list filtering and tool-call routing are separate; unlisted
  tools must not be presumed denied. HTTP start.rs/server.rs must not
  be presumed to authenticate incoming clients. Prove explicit
  inbound authorization and denial of unapproved direct calls.
* Next implement a separately enforced read-only HomeLab diagnostic
  endpoint with a small fixed list of tools, no administrative
  credentials, no generic forwarding, no mutation, and no route
  from the PCTX execution network to the full privileged MCP.
  Discovery filtering, prompt instructions and the Deno sandbox
  do not replace backend enforcement. Test negative calls, direct
  RPC, isolation, time/output/concurrency bounds and untrusted data.
* After CI and owner review, pilot on TrueNAS with a distinct private
  connector/tunnel identity; do not reuse the existing tunnel secret.
  Verify actual access, resource impact and backup scope. Keep the
  direct administrative recovery path. Only after successful pilot
  and independent owner-controlled migration consider integrating
  PCTX into the control-plane Compose lifecycle.
* Humboldt gets a separately configured instance and research-only
  MCP, credentials and network. Do not aggregate it with HomeLab
  management. Share a reviewed runtime image where suitable, never
  permissions. No GPU or local model dependency. Benchmark concurrent
  research and infrastructure diagnostic workloads before choosing
  production resource limits. Independent limits isolate workloads
  but do not eliminate shared CPU, disk or memory contention.

No new write authority, runtime installation, or actual security proof
of PCTX is claimed by this candidate. Do not run the synthetic fixture
as a production service. The existing Humboldt deployment remains a
separate project and requires its own recovery and release gates.

## Restricted diagnostic endpoint candidate

The separate diagnostics.py process registers exactly three tools (pools,
apps, alerts) on its own FastMCP server. Its backend uses three fixed
TrueNAS read RPCs and verified TLS, no redirects/proxy, no generic query
or administrative MCP connection. Returns bounded scalar fields only,
explicit coverage, timestamp, possibly_more, or an unavailable result.
The persistent upstream session serializes requests (busy rather than
queue), has a 20-second operation deadline, and rate-limits login/reconnect
without automatic retry. Pool capacity and app state are not full health
or recovery evidence. Alert free text, private configuration, credentials
and filesystem reads are excluded.

For eventual production, provision a *new* dedicated non-admin read-only
TrueNAS identity and independently verify its effective permissions.
DIAGNOSTICS_TRUENAS_URL, DIAGNOSTICS_TRUENAS_USERNAME and
DIAGNOSTICS_TRUENAS_API_KEY belong only to the diagnostic service.
DIAGNOSTICS_BEARER_TOKEN is a separate random URL-safe secret shared only
with the designated PCTX client, not the TrueNAS key or tunnel secret.
The endpoint refuses missing/invalid bearer tokens on all HTTP methods.
Never publish the HTTP port or attach it to the administrative network.
The owner must verify TLS, private network and actual role restrictions
before any live credential is supplied. Never copy the old MCP env file.

CI uses a synthetic injected backend and mock WebSocket transport, verifies
fixed RPC and credential/header handling, checks denied direct access and
unregistered mutation calls, and exercises authenticated PCTX execution
against the real restricted MCP application in a network-none container.
This is not live TrueNAS authorization, physical network separation,
TLS handshake, PCTX sandbox escape testing, or end-to-end tunnel security.
PCTX's own inbound authorization, egress isolation, output/concurrency
limits, separate production image and deployment configuration remain
required before deployment. No new permission or runtime change here.
