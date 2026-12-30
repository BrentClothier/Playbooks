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

## Separate release-candidate images and native Compose

The release workflow builds two targets from the same reviewed Dockerfile:
`ghcr.io/brentclothier/homelab-diagnostics` and
`ghcr.io/brentclothier/homelab-pctx`. It tests the exact images again in
disposable CI before publication on main and reports immutable digests.
Use the verified digest references, not floating tags. Major tested
Python packages and the PCTX release archive are pinned; the full
transitive dependency lock, SBOM and independent vulnerability review
are still required for a production security assessment.

The new compose.production.yml is for a separate pilot app, NOT a
replacement for homelab-mcp. No tunnel is included. Neither service
publishes a host port or mounts host data. PCTX attaches only to a
dedicated internal execution network. The diagnostics service also
attaches to a separate bridge for the fixed verified-TLS NAS read
connection. Do not join either service to the administrative app's
network. The internal network is a design control, not proof of actual
host/firewall isolation; verify host/LAN/Internet and other app
reachability on TrueNAS before connecting live services. The diagnostic
bridge does not itself restrict outbound traffic to one IP.

PCTX listens only on 127.0.0.1:18080 within its container. A separate
FastMCP gateway process listens on 18081 and registers only three
Code Mode tools. It requires its own bearer on all HTTP requests and
rejects extra discovery targets. It uses a fixed loopback upstream,
permits one gateway tool invocation at a time, limits code to 16 KiB
and returned text to 64 KiB, and applies a 100-second outer deadline.
These limits apply after request/response decoding; they are not hard
wire-size or memory guarantees, and timeout/cancellation does not prove
an upstream execution stopped. The two processes share a container and
UID, so distinct process environments are not a privilege boundary.
The Docker CPU/memory/PID caps are starting test values, not measured
production requirements. Healthchecks establish TCP listening only.

Use distinct privately generated bearer tokens for gateway ingress
(PCTX_INGRESS_TOKEN) and the PCTX-to-diagnostics connection
(DIAGNOSTICS_BEARER_TOKEN); neither is a TrueNAS key or tunnel secret.
The read-only NAS credential is held only by diagnostics, not PCTX.
All settings are owner-provisioned. Resolve the reviewed Compose file
privately with the immutable references and distinct secrets; do not
commit or print the rendered configuration. Keep private recovery
copies. Never copy the administrative MCP environment. Deployment
requires verifying effective non-admin API permissions, certificate
trust, actual network boundaries, ingress access, and the intended
NVMe backup scope. Do not reuse the existing tunnel identity. Confirm
the new connector's ability to pass the required authenticated header
(or review a dedicated authenticated transport design) before adding a
new tunnel. Do not weaken the bearer gate to obtain connectivity.

Release CI exercises the actual separate images using a mounted
synthetic fixture, both networks internal, no NAS connectivity,
no published ports, and no real secrets. It checks the rendered
production Compose boundary, inaccessible raw PCTX port from a peer
container, unauthorized/duplicate/incorrect bearer rejection, denied
tool and detail requests, code/result limits, and a three-tool batch.
These are compatibility and targeted boundary tests, not exhaustive
sandbox or network penetration tests. TrueNAS deployment, the distinct
private connector, and live workload benchmarking remain separate
owner-reviewed milestones.

## Owner-deployed pilot checkpoint (December 23, 2026 Pacific)

PR 126 merged and tested images published. Exact registry references:
- ghcr.io/brentclothier/homelab-pctx@sha256:a9a72ed8b2c70ebda880d853cfe118349308ea0a446c723ef1b87837806c6265
- ghcr.io/brentclothier/homelab-diagnostics@sha256:790d0029d3252b608823b55fb3e9d7dab1badc036cfc33560113b56ca4dcc31a

Owner installed the private standalone Compose pilot with configuration-only
NVMe appdata dataset (0700) and env/Compose files (0600). Native app conversion
is separate. Dedicated non-shell READONLY_ADMIN identity (broad read role,
not granular RPC privilege); fixed diagnostic surface enforced in backend.
Used previously verified NAS HTTPS listener after native TLS certificate
failure. No existing admin credential reuse. Owner-generated private tunnel
override adds a separate internal ingress network and tunnel outbound bridge,
with static distinct bearer injection for discovery and runtime. No published
ports. Keep the two existing tunnel identities distinct and do not overwrite
the owner's reviewed effective override or private recovery files.

Owner reported live TLS, three queries, authenticated gateway and missing
auth rejection, one live batch 1.042s / 4,100 returned bytes, then successful
end-to-end connector execution in a separate conversation. Before tunnel
addition, targeted tests verified execution network internal, raw PCTX port
blocked from diagnostic peer, allowed diagnostic endpoint reachable, direct
admin MCP/NAS API/test external IP unreachable from PCTX. After tunnel
addition, all three containers healthy; health is not egress or tool
authorization proof. Original direct MCP and tunnel independently observed
unchanged. Sample PCTX and diagnostics memory about 264 MiB combined before
tunnel addition; not peak consumption. No real token benchmark yet.

Post-tunnel owner checks passed December 23 at 19:07 Pacific: expected network
memberships, both internal networks and exact peers, no published ports or
privileged mode, diagnostic and gateway connectivity, blocked raw port and
blocked direct admin MCP, NAS API, NAS LAN HTTPS and external TCP target from
PCTX with reachable host baselines. No config changes. Independent authenticated
three-diagnostic batch also succeeded at 19:05 Pacific. These tests are targeted,
not exhaustive security verification. Remaining admission checks: effective
private connector audience and installation policy, scheduled independent NVMe
configuration replica, equivalent direct and batched workload benchmarks.
Recheck isolation after relevant changes. Existing daily Health Watch prompt
updated and verified saved, daily 20:20 Pacific unchanged; scheduled PCTX access
and result coverage are not yet verified. Preserve direct backup checks and
read-only fallback. Preserve exact existing
images/credentials; no public ports, no new privileges, no automatic writes.
The private combined HomeLab plugin references both existing apps. Its
bundled skill and direct reads passed in selected-plugin tests, and the owner
reported a successful ordinary Chat PCTX-only batch at 18:50:51 Pacific
December 23 after initial tool exposure failures. All three diagnostic
reads succeeded with zero direct calls or writes. Static tools enabled,
dynamic discovery disabled before success; cause of delayed exposure remains
unproven. Preserve both original app registrations and tunnels, and keep
original packages for recovery. Primary combined plugin v0.1.28 independently
verified private and owner-only with both bindings unchanged. Plugin routing
may prefer these three functions only; direct MCP remains required for broader
diagnostics and guarded changes. No infrastructure modifications or new
permissions were required for combined plugin creation.

## Native TrueNAS cutover (December 28, 2026 Pacific)

Historical pilot preparation above is superseded for current lifecycle. Owner verified scheduled NVMe replication job 43478 and matching source/independent read-only replica snapshot GUIDs; zero written before candidate preparation. Capture actual deployed Compose files and exact local image identities privately, not the historical two-service candidate alone. Render with original private interpolation inputs and exact pinned image refs; compare configured env values with live containers without printing secrets. Initial render without those inputs failed closed. Create separate root-private raw per-service env files in existing NVMe configuration dataset; remove old Compose project/network names, retain all four network definitions and exact memberships. Normalized effective Compose equality passed. Owner stopped all three standalone containers without removing them, installed separate native custom app homelab-pctx using validated YAML. No storage move, new credential, image change, app binding change or action refresh. Direct administrative app unchanged. Live direct reads and independent three-function PCTX batch passed; ten native apps running, three pools ONLINE and no active warning/critical alerts. Owner verified exact old/new image IDs, complete runtime environment sets, resource limits and security flags, no mounts/ports, expected network peers and internal flags. Seven targeted TCP checks passed: diagnostics and gateway listener reachable; raw PCTX blocked from diagnostic peer; administrative MCP, NAS API, NAS LAN HTTPS and external test target blocked from PCTX with host baselines. This is targeted point-in-time verification, not exhaustive isolation or restart/failover proof. Gateway TCP reachability alone is not authentication; authenticated execution separately succeeded. Preserve stopped standalone containers, original private configuration and independent recovery bundle; do not start parallel same-identity tunnel. Rollback requires owner stopping native app and confirming tunnel stopped before starting originals. Verify first scheduled replication of new configuration Dec 29 04:15 and preserve native app definition recovery separately. Next reviewed read-only expansion and real workload benchmark; no write grants or arbitrary RPC.

## Read-only health summary v1 (candidate)

The first reusable workflow is a fixed zero-argument gateway tool,
`health_summary`, using a constant TypeScript invocation of the versioned
`Diagnostics.healthSummary()` implementation. It uses the same authenticated
gateway, serialized Code Mode execution and bounded result path as dynamic
scripts. No generated script, user-controlled RPC, new credential or network
access is required. Existing discovery/details/execute tools remain available.

Two additional independent diagnostic functions (`Diagnostics.snapshotTasks()` and `Diagnostics.replicationTasks()` in TypeScript; snake_case at the MCP server) expose bounded metadata from
`pool.snapshottask.query` and `replication.query` (fixed arguments and 100-row
limit). Only task ID, enabled/recursive flags, known task state, standard
snapshot timestamp suffix and selected replication job metadata are returned.
No dataset paths, error text, scripts, credentials or raw task configuration
are returned by these new projections. Unavailable or malformed values are
explicitly unknown. The fixed workflow collects pools, apps, alerts, snapshot
tasks and replication tasks sequentially, records per-group coverage and
partial/unavailable status, counts running/online entries and reports
exceptions, update flags and alert metadata. A 65-second collection deadline
preserves partial results; existing outer timeout, input/output bounds,
one-in-flight RPC and gateway serialization remain unchanged. Collection
completeness is not an overall healthy verdict. Empty inventories do not prove
expected workloads exist, and reported job success is not matching GUID,
freshness, application consistency or restore evidence. Direct TestApp remains
necessary for independent verification, HA, routine database backup and
recovery evidence, app mounts and exact running image identities. No
maintenance decisions or writes are enabled.

CI checks fixed RPC arguments, strict metadata projection/redaction, denied
mutation and unknown requests, partial/truncated and deadline results, original
dynamic execution, authenticated gateway and the actual fixed summary through
both release-candidate images. The production app still needs owner-controlled
deployment of both reviewed image digests together, preserving all current
network boundaries, env files and separate tunnel. Verify existing credential
authorization for the two additional read methods; if denied, report unavailable
and do not broaden the role. Refresh only the existing PCTX app's approved
action snapshot if needed to expose the new fourth outer tool; preserve audience
and administrative binding. Recheck the original tools, new functions, fixed
workflow, targeted isolation and independent direct connector. If the new outer
tool is not yet exposed, the existing execute tool can call the fixed
Diagnostics workflow after actual discovery. Benchmark equivalent workloads
including discovery, execution and output; no token or latency savings claimed.
Do not use this workflow as a substitute for the existing scheduled Health
Watch's recovery and freshness gates until live parity is established.

## Read-only backup audit v1 (candidate)

The zero-argument gateway tool `backup_audit` invokes the constant
`Diagnostics.backupAudit()` workflow through the existing authenticated,
serialized and bounded Code Mode path. This is the second reusable fixed
workflow; original health summary and dynamic discovery/execution remain.

Reconcile the three established profiles against expected task IDs and
source/target/recursion/local PUSH/automatic association and enablement:
NVMe appdata (7/3), Personal (5/2) and SATA appdata (3/1). Read the existing
two bounded task inventories, then issue at most one fixed root-pair
`pool.snapshot.query` per eligible profile. The internal query derives only
an allowlisted standard snapshot suffix from the reported replication state
and combines it with two fixed dataset roots; no caller-supplied dataset,
filter, path, task ID, credential or RPC is accepted. Limit three rows to
detect unexpected results. Require exact source/replica snapshot identity,
positive matching GUID and creation values and age within 36 hours. Compare
latest snapshot task label to replicated label separately. Return only
profile labels, task IDs/states, timestamp suffixes, equality/age and
assessment; never raw dataset paths, GUIDs, task config or errors.

Missing, unavailable, duplicate/truncated inventories, changed layout,
reported failure, unmatched labels, malformed/missing/mismatched/stale
root pairs and deadlines must not appear as a healthy backup. The 65-second
collection deadline and prior per-RPC, gateway and output bounds remain.
A fresh matching root pair is not proof of every recursively replicated
descendant, full policy/retention compliance, application quiescence, archive
freshness, HA backup, file bytes, offsite retention, restore or readiness.
Continue direct TestApp checks for those separate evidence classes; do not
replace existing Health Watch backup and restore gates.

CI adds synthetic profile/identity, stale/future/missing/mismatch, fixed
query, denied arbitrary path, failure, deadline and redaction tests, plus
actual two-image authenticated gateway audit. Owner-approved paired
deployment may use the independent administrative MCP release workflow
(PRs 137/138); no PCTX write capability, new network access or credentials.
Verify published main commit and both exact image digests, fresh plan,
private recovery copies, separate approval, tracked job, both connectors,
targeted isolation, and owner functional verification before closing.
Refresh only existing PCTX approved actions for the fifth outer tool when
required. Live role compatibility for the additional snapshot read and
live audit parity remain to be established; never broaden the role to
make a diagnostic pass. No token savings claimed.


## Application update audit candidate

The fixed outer `app_update_audit` invokes `Diagnostics.appUpdateAudit()` with no arguments. It reuses the existing bounded `app.query` RPC with configuration and schema retrieval disabled. It projects strict version strings, typed flags, state, and catalog/custom classification; unknown or conflicting metadata stays explicit. Catalog `human_version` is parsed only when its exact installed catalog suffix is present. Equal application version strings are not proof that a catalog update is harmless; image flags do not identify exact image digests. Custom apps require separate Git release review. No changelog text, raw metadata/config, URLs, paths, credentials, new RPC, network access, grants, or write actions. The result never authorizes maintenance.

The calling assistant must separately review exact installed-to-target catalog diffs and official upstream release/security notes outside PCTX, including dependency and database major-version changes, then obtain approved direct backup/restore, runtime and maintenance evidence. The database review flag identifies known database-backed HomeLab applications only; false is not proof of no database dependency. Preserve owner deferrals unless new substantive evidence warrants review. No auto-upgrades, no permission expansion. Unit/fixture and actual release-image CI must pass before owner-approved guarded deployment; refresh action discovery and test both connectors and isolation separately afterward. No production deployment claimed by this PR.


## Storage and capacity audit candidate

Fixed outer `storage_audit` calls `Diagnostics.storageAudit()` with no arguments, reusing only `pool.query`. At most 32 pools, 256 topology nodes per pool and depth eight; truncation or malformed topology is explicit. Existing pool/health contracts unchanged. Capacity is reported allocated/size (investigate above 80%, urgent above 90%, matching existing watch thresholds); not a dataset-usable space calculation. Fragmentation is independent. Vdev evidence consists of counts, including unknown states, reported error counters and available spares; no device identifiers, paths, GUIDs, raw topology or error text. Counter coverage is separate from reported errors; zero observed errors without full counter coverage is not zero actual errors. Scan function, state, errors and timezone-aware ISO timestamps are projected; missing/unsupported fields are unknown and a resilver is not a scrub. No new RPC, grants, routes, SMART polling, scrub starts, capacity history or forecasts. Direct approved TestApp disk temperatures, scrub schedules, dataset and detailed storage evidence remain necessary, and growth requires comparing dated samples. No automatic cleanup, feature flags, memory tuning or maintenance. Synthetic and release-image CI precede explicit guarded deployment and independent live verification. Do not change Health Watch thresholds or remove deeper checks until coverage is demonstrated.
