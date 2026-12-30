# PCTX host isolation evidence v1 — owner installation

This is a candidate until CI, reviewed owner installation and live tests pass.
It replaces the repeated manual probe script, not owner deployment approval.
Neither MCP receives a Docker socket, arbitrary execution, SSH, new
credentials or host mounts. The fixed helper runs locally as root under
TrueNAS native cron, with no arguments, no remote invocation, and no Git
checkout/download at runtime. Its only writes are its lock and bounded
private evidence marker. It never changes apps, networks, firewall or storage.

## Installation (owner-only)

1. Preserve the working native config and both connector recovery paths.
   Verify Backup/system is the actual mounted ZFS filesystem, root owned
   without group/world write or ACL grants. Never change ACLs to make a
   failed verifier pass. If the existing layout differs, stop for review.
2. From the reviewed merged commit, obtain scripts/truenas/pctx_isolation_verify.py
   and verify the exact Git blob identity before installing it. Install into
   /mnt/Backup/system/pctx-isolation/ as root-owned mode 0700; root-owned
   directory and markers/ subdirectory mode 0700, no ACL grants. Verify
   /usr/bin/docker, /usr/bin/python3, /usr/bin/findmnt and /usr/bin/timeout
   and /usr/sbin/ip and /usr/bin/nsenter on the NAS. No shell/SSH grant, new dataset or service.
3. In the same private directory create root-owned mode 0600
   lan_https_ipv4 containing only the owner's actual TrueNAS LAN HTTPS
   IPv4 address on a single line. Do not commit or print it. The NAS API
   endpoint is resolved privately from the running diagnostic container.
   No raw config or credentials appear in the result. Owner verifies the
   chosen LAN target, host positive baselines and retained helper bytes.
4. Run the exact command manually once from the independent console:

       /usr/bin/timeout -k 5s 120s /usr/bin/python3 -I /mnt/Backup/system/pctx-isolation/pctx_isolation_verify.py

   Require state PASS, boolean checks true, and IPv6 statuses BLOCKED,
   NO_TARGET, NO_LISTENER, NO_ROUTE or NO_CONFIGURED_IPV6 as applicable. Investigate FAIL or
   UNVERIFIED without relaxing controls. Run with normal installed root
   ownership and exact private settings. No generic execution via MCP.
5. Only after successful owner test, create a native root cron job with
   this exact command, every five minutes, no arguments or interpolation.
   Use native UI; retain exact job identity. This cadence and the 15-minute
   evidence lifetime are conservative starting choices. No automatic
   installation or creation of cron jobs from MCP. Confirm a scheduled
   result and bounded runtime. The external probe opens a TCP connection
   to one fixed external IP:443 each run; no application data is sent.
6. Deploy the reviewed administrative MCP image manually (independent
   owner control, never self-redeploy); refresh its existing approved
   action snapshot without changing audience. Query the new
   pctx_release_isolation(plan_id) for the latest successful release
   (including a completed receipt); verify PASS and isolation_verified.
   New releases can use this read after successful tracked deployment.
   Keep owner functional tests on both connectors. Explicit finish
   confirmation, functional_reviewed and isolation_reviewed still required;
   host_evidence_reviewed=true rechecks fresh evidence at finish and
   records its observation time. Manual reviewed test path remains
   available, not an automatic fallback. No automatic rollback.

## Coverage and failure behavior

The verifier uses fixed compose labels and four exact network inventories.
Checks actual attachments, membership, internal bridge flags, valid IPv6 layout,
no mounts, published ports or extra privileges; checks PCTX/diagnostic
security settings. Runs bounded, fixed TCP probes under the diagnostic
UID inside the existing reviewed containers. Requires permitted connections,
raw listener positive baseline, blocked raw port from peer, and positive
host baselines for all fixed restricted IPv4 targets before blocked tests.
No arbitrary host, port, command, file reader, or generic Docker action
exposed. Dual-stack bridges are supported when enabled networks report
distinct valid assigned IPv6 unicast addresses. Both internal bridges
must be dual-stack if any pilot network is IPv6-enabled. Verify actual
IPv6 source address binding in the PCTX and diagnostic containers without
opening a listener, and attempt raw PCTX connections from the diagnostic
peer to both PCTX IPv6 addresses. The IPv4 raw listener positive baseline
remains required; the IPv6 raw probes demonstrate point-in-time
unreachability, not an IPv6 listener positive baseline.

Test only assigned administrative IPv6 addresses, the configured API
endpoint's resolved IPv6 addresses, global-scope IPv6 addresses on the
exact owner-selected NAS LAN interface, and one fixed external IPv6
address. IPv4 and IPv6 target sets are bounded to four addresses each.
For restricted IPv6 endpoints, BLOCKED requires positive host baselines
and negative PCTX probes. NO_TARGET means no eligible IPv6 address was
reported or resolved; it is not proof of blocking. BASELINE_UNAVAILABLE
or UNVERIFIED prevents a PASS, and REACHABLE is a failure even if the
host baseline failed. Two explicit alternatives cover the observed
IPv6-enabled but IPv4-service-only host: NO_LISTENER requires no TCPv6
listener on port 8000 in the exact administrative container namespace
before and after negative probes (bounded /proc/PID/net/tcp6 reads);
NO_ROUTE requires the exact kernel network-unreachable response from
a fixed IPv6 route lookup for the selected external test address on
both host and PCTX before and after negative probes. These are limited
point-in-time non-exposure observations, not BLOCKED results or proof
of firewall enforcement. Any successful restricted probe overrides
absence evidence; contradictory, changing or unrecognized route/port
results stay unverified. nsenter is used only locally by the reviewed
owner-installed helper for that read-only network-namespace route query;
no shell, executable or target argument is exposed to MCP. No new grants.
Do not enable IPv6 upstream or open listeners merely to satisfy baselines. No configured IPv6 networks is explicitly reported
as NO_CONFIGURED_IPV6. Do not change networking to accommodate the helper.
The existing marker protocol and administrative MCP image are unchanged;
MCP coverage text remains conservative IPv4 metadata coverage and does
not independently expose the individual IPv6 statuses. Preserve the
owner's first live detailed result privately. No link-local, UDP,
exhaustive address or routing audit, or signed attestation. Probes trust
the reviewed container Python implementation. Runtime and networks are
rechecked after probes.

The marker filename contains only PASS/FAIL/UNVERIFIED, UTC start time,
and SHA256 of four exact container IDs. Contents are a fixed two-byte
placeholder; no data extraction. Root-owned, private same-mount files,
single link, exact name, bounded size, fresh time and matching current
identity are checked by the read-only administrative MCP, with repeated
inventory and stat checks. A new attempt invalidates old pass before probes.
Unexpected/duplicate entries fail closed; do not delete unknown files to
force a pass. If installation or cron fails before invalidating a previous
result, it can remain visible until its 15-minute expiration. A changed
container ID invalidates it immediately. The observation is point-in-time;
same-ID restart or network drift after the test can escape detection until
the next test. This is not signed attestation, full firewall review,
exhaustive isolation or proof of restore readiness. No new permission or
PCTX RPC is required. Root-side probe execution and private metadata
validation remain separate from CI and live functional verification.

Rollback: disable only the new exact native cron job, keep the helper and
private evidence for investigation, use the existing owner-performed
isolation checklist. No new privileges to revoke; do not delete production
data or reset release receipts. Administrative image rollback remains
owner-controlled. No changes to PCTX images are necessary for this feature.
