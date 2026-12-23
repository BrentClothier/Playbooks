# Gaming workstation power control (owner installation required)

Two fixed tasks, separate private credentials, no arbitrary shell/API proxy,
automatic shutdown or public ingress. The reviewed helpers in this directory
must be installed from a verified immutable Git revision, not fetched and
executed as root on every request. Keep actual MAC/IP, host keys and all
credentials private. Preserve the existing backup runner and its credentials.

## Host setup and trust boundaries

On the always-on TrueNAS host, provision a dedicated non-administrative local
account named homelab-wake. On the Mint gaming workstation provision a distinct
non-administrative account named homelab-shutdown. Each requires a working
non-privileged shell for a forced command, no password login, no other keys,
no admin groups, and no Tailscale SSH bypass. Limit SSH reachability to the
trusted LAN/runner path; do not change existing administrator access. Confirm
the actual Semaphore-to-host route and host identity. For TrueNAS use native
persistent account and sudo settings, not edits to generated configuration.

Install power_host.py on each host in an owner-controlled persistent directory
as root, mode 0700. All ancestors must be root-owned and not group/world
writable; verify the Git blob identity before installing. Use a root-owned
mode 0600 config.json on TrueNAS containing only these private keys:
interface_ipv4 (the actual LAN source IPv4 with prefix, not a Tailscale IP)
and mac (the verified gaming Ethernet MAC). The host must have IPv4 LAN
broadcast connectivity to the powered-off gaming NIC. The Python helper sends
three UDP magic packets from that address; it does not prove power-on.

Grant passwordless sudo ONLY for the exact operation on each host (substitute
the verified root-owned paths):

    /usr/bin/python3 -I /ABSOLUTE/POWER/PATH/power_host.py wake --config /ABSOLUTE/POWER/PATH/config.json
    /usr/bin/python3 -I /ABSOLUTE/POWER/PATH/power_host.py shutdown

The first grant belongs only to homelab-wake on TrueNAS; the second only to
homelab-shutdown on Mint. No SETENV, wildcards or interpreter-only grants.
Use visudo/native sudo validation and test unrelated sudo commands are denied.

Generate separate dedicated ed25519 keypairs privately. Install only the
matching public key in each user's authorized_keys as a single restricted
forced-command line:

    restrict,command="/usr/bin/sudo -n /usr/bin/python3 -I /ABSOLUTE/POWER/PATH/power_host.py wake --config /ABSOLUTE/POWER/PATH/config.json" ssh-ed25519 WAKE_PUBLIC_KEY

    restrict,command="/usr/bin/sudo -n /usr/bin/python3 -I /ABSOLUTE/POWER/PATH/power_host.py shutdown" ssh-ed25519 SHUTDOWN_PUBLIC_KEY

The forced command disregards SSH_ORIGINAL_COMMAND. Verify account/password
policy, forwarding/PTY denial and lack of generic sudo before use. Do not
execute a live shutdown to test restrictions without owner authorization.
These keys can invoke the exact operation outside Semaphore; revocation is
server-side. Do not reuse backup keys or the owner's personal key.

## Semaphore private variable groups

In HomeLab TrueNAS Operations create two private variable groups named
Gaming Rig - Power On and Gaming Rig - Power Off. Store these environment
variables, not JSON extra arguments:

- HOMELAB_POWER_OPERATION: wake or shutdown respectively
- HOMELAB_POWER_HOST: verified reachable NAS LAN hostname/address or Mint LAN
  hostname/address respectively (confirm the container has a route)
- HOMELAB_POWER_HOST_KEY: ssh-ed25519 plus base64 host public key, no comment,
  read from the respective trusted host console, not unverified ssh-keyscan
- HOMELAB_POWER_KEY_B64: base64 of the matching dedicated private OpenSSH key
  (secret environment variable; never in Git/chat/task arguments)

Only reviewed operators can edit templates, groups, repository and branch.
The script requires a working OpenSSH client and Python on the runner.
Main is a trusted reviewed branch, not immutable execution; keep branch
protection and restrict repository/template writers. Private environment
groups and SSH restrictions are owner-established, not verified by MCP.

## MCP deployment and execution

The new preflight action semaphore_gaming_power_preflight is read-only and
returns metadata and execution eligibility, not credential contents.
For creation only, owner explicitly enables
SEMAPHORE_GAMING_PREPARE_ENABLED=true in the private MCP environment and its
Compose service mapping. Keep the existing native HTTPS endpoint, token,
verification and explicit project/template scopes unchanged. Do not deploy
the server from its own tunnel. Owner deploys a tested image, refreshes
actions, and calls the preflight; then call
semaphore_prepare_gaming_power_templates with
prepare:gaming-power-templates. Both private groups must exist. The action
creates only the two fixed templates, never overwrites, never runs a task
or changes execution eligibility. A partial create is possible; inspect and
repeat after resolving errors. Disable the create flag after provisioning.
If exact template pairs are configured, owner adds only the two returned
IDs to the existing allowlist. Do not widen to a global wildcard. Verify
preflight again and the allowed template list.

## Live verification

First test wake when the owner has intentionally shut down the machine:
verify the task result, then independently verify the machine boots, logs in,
and Sunshine/Tailscale connect. A successful packet transmission is not a
verified boot. No public forwarding or WoL through a powered-off Tailscale
node is required.

Shutdown is conservative: close Steam and other gaming clients, save work,
stop AI jobs and containers before requesting it. It blocks known process
prefixes, GPU compute processes and running containers on the default local
Docker daemon; diagnostic failure blocks shutdown. The only compute exception
is a PID whose live executable matches the root-owned, non-writable native
Sunshine binary at /usr/bin/sunshine or /usr/local/bin/sunshine, or a
system-installed stable Sunshine Flatpak (dev.lizardbyte.app.Sunshine). For
Flatpak, the sandbox-visible /app/bin/sunshine is insufficient: the actual
executable device/inode must match the protected active system deployment
under /var/lib/flatpak/app, with root-owned non-writable ancestors. User
installations, unexpected deployment paths, and stale or mismatched binaries
are not exempt. All reported NVIDIA hardware encoder session counts must be zero
and the fixed loopback GameStream serverinfo endpoint on default port 47989
must explicitly report FREE and currentgame 0. Unsupported paths, malformed
status, active encoder sessions, busy status or unavailable telemetry block
the exception. No credentials or remote endpoints are used. These observations
are not a comprehensive or authenticated streaming-session inventory; software
encoding, session races and local status spoofing remain limitations. The
owner must disconnect active streaming sessions and save work before shutdown.
It checks logind sessions against a private root-owned shutdown-policy.json
in the installed helper directory, containing only desktop_uid (the owner's
verified numeric UID). Permit at most one local seat0 X11/Wayland user session
for that UID and one seatless remote sshd session for homelab-shutdown; other
sessions or invalid telemetry block. Install the policy mode 0600 with protected
ancestors. The helper uses logind PowerOffWithFlags with the
SD_LOGIND_ROOT_CHECK_INHIBITORS flag (1), not systemctl's client-side blanket
session refusal, and checks shutdown block inhibitors before calling logind.
Delay inhibitors are handled by logind. No force, ignore-inhibitors flag,
termination of sessions or fallback power-off path. Session/workload checks
are snapshots, not atomic with power-off; save work and disconnect streams.
Missing policy or unsupported logind interfaces block shutdown. A rejected or
ambiguous request must not be automatically retried. This is not a complete proof of idleness: unknown CPU jobs,
other container engines, active Sunshine desktop streams and unsaved GUI
documents may escape detection, and a job can start after the check. Do not
use autonomous or scheduled shutdown. Obtain owner confirmation before the
first live power-off test; do not force or kill workloads to make it pass.
A connection lost during graceful poweroff is an ambiguous outcome, not a
reason to retry; verify the machine independently. The client distinguishes
request_accepted (clean SSH result), host_acknowledged_transport_error
(valid affirmative host response but nonzero SSH exit), blocked (recognized
preflight rejection), and outcome_unknown (ambiguous or missing response).
host_acknowledged is separate from accepted and may be null when no valid
reply arrived. state_verified remains false for every runner response. An
ambiguous result retains a nonzero task exit; Semaphore may display Error
even when the machine actually shut down. Read the structured outcome, not
the task color alone. No automatic retry or conversion to verified success. Use owner local console
for any failure, not a bypass of the guard.

Rollback: revoke the two public keys, remove only the corresponding sudo
grants and exact template execution permissions, disable the new accounts
and create flag; leave backups, NAS and game data untouched.

## Phase 1: authenticated host readiness (owner staged opt-in)

The existing wake and shutdown templates remain unchanged in Semaphore. The Git-backed wake entrypoint defaults to the old request-only behavior until the owner explicitly enables the new readiness check. The shutdown helper, credential and safeguards are unchanged. No new MCP tool, image, admin grant or action refresh is required to use this script revision.

Install reviewed status_host.py on Mint in a root-owned non-writable directory, mode 0755, with protected ancestors. Create a dedicated unprivileged homelab-status account (no admin, sudo, docker group, password or other keys). Use native persistent account configuration, a non-privileged shell and a separate new ed25519 key. Restrict the only authorized key to the exact command, with restrict (no PTY/forwarding/user rc), e.g.:

    restrict,command="/usr/bin/python3 -I /ABSOLUTE/STATUS/PATH/status_host.py" ssh-ed25519 STATUS_PUBLIC_KEY

No sudo grant is needed. Verify key policy, account groups, host key from trusted console, route from Semaphore and absence of unrestricted access. Do not reuse shutdown or wake keys. Private key must remain in the private Semaphore variable groups, never Git or chat. Status helper runs only two fixed systemctl reads and reads current boot ID; no Docker, GPU, filesystem listing, power command or arbitrary shell. Raw boot ID is only used internally for correlation and not emitted in task output.

Create a separate private variable group for Gaming Rig - Status with only:
- HOMELAB_STATUS_HOST (Mint LAN hostname/address; owner verified)
- HOMELAB_STATUS_HOST_KEY (trusted Mint ed25519 public host key, same format as power keys)
- HOMELAB_STATUS_KEY_B64 (base64 of separate dedicated private OpenSSH key; secret)

Owner creates one fixed Python template in existing HomeLab project using same reviewed Git repository/main, scripts/gaming/semaphore_status.py, status-only group, no override arguments/branch/inventory/environment, no schedule. Do not enable the previous create-only provisioning flag or widen MCP scopes. Owner verifies exact template and may authorize only that ID if needed. Test with workstation intentionally on; status is read-only. Confirm ONLINE, host_ready=true, compute_ready=null. While workstation is intentionally off, test status returns UNKNOWN and nonzero, not physical OFF. Do not power off merely for this test without explicit owner authorization.

After successful status test, add the same three status variables to the existing wake private group, preserving original wake variables; set HOMELAB_WAKE_VERIFY_READY=true. Do not add status key to shutdown group during Phase 1; Phase 2 below requires a separate explicit opt-in. Confirm the Semaphore task timeout permits the existing 90-second wake request plus bounded 15-second initial status probe and 180-second readiness wait (allow at least 5 minutes). Invalid gate/config fails closed before any wake. If already reachable, no packet is sent. If unreachable/unknown, invoke the existing fixed wake request once, then poll authenticated status every 5 seconds; no resend or fallback. Two consecutive ready samples with the same boot identity are required: systemd running and multi-user.target active. Degraded systemd is not ready. Timeout, wrong host key, unavailable helper or malformed output cannot report success. Return nonzero unless host readiness is independently observed; separate request_accepted, host_acknowledged and request_outcome from host_ready. A lost/failed wake acknowledgement can coexist with independently observed host readiness. No claim of causation.

This phase establishes host readiness only; compute_ready is null until separate reviewed GPU/Docker/storage/lease checks and dispatch authority exist. ONLINE does not imply idle, safe shutdown or workload readiness. No authenticated response means UNKNOWN; no network-only probe proves physical OFF. Status polls must finish before shutdown session checks (the additional SSH session could correctly block shutdown). Shutdown observation is covered by Phase 2 below; leases are future separate work; no scheduled or autonomous shutdown. To revert wake to legacy request-only semantics, remove or set the readiness gate to false and clearly treat task success as request acknowledgement, not ready. Revoke status key and remove only the new template/group when no longer needed.


## Phase 2: acknowledged shutdown with independent endpoint observation

December 23 live Phase 1 evidence: project 1 template 6 status task 28
reported authenticated ONLINE and host_ready=true. Wake task 29 reported
host_ready=true and wake_requested=false on an already running host.
Shutdown task 30 was blocked by gpu_encoder_active; owner closed Moonlight
and explicitly authorized task 31, which received host acknowledgement
but lost the SSH exit exchange. Status task 32 reported UNKNOWN, not OFF;
owner physically confirmed power-off. Cold boot task 33 completed in 66
seconds with wake_requested=true, request_accepted=true and verified
host_ready=true. All used the reviewed PR 120 merge. GPU/Docker/workload
readiness is still unverified.

The Phase 2 client is opt-in; no Mint helper, sudo, SSH policy, template,
MCP image, allowlist or action changes are required. After review/merge,
owner adds the three existing read-only HOMELAB_STATUS_* variables to the
existing private Gaming Rig - Power Off group and explicitly sets
HOMELAB_SHUTDOWN_VERIFY=true. Preserve original shutdown credentials and
operation. The two HOST values must be the same fixed private LAN IPv4
address, both host key pins must match, and keys must remain distinct.
This is a deliberate change to Phase 1's status-group distribution; do
not grant any new remote command or sudo authority. No secrets in Git,
chat or logs. Allow at least 3 minutes for the initial authenticated
probe, existing 90-second command and 60-second observation budget.
Absent/false gate preserves legacy request-only behavior; invalid gate
or missing/mismatched configuration fails closed before shutdown.

The runner authenticates to the status account first and requires a valid
running/degraded sample. The read-only SSH session ends before the one
existing guarded shutdown request, so it does not intentionally overlap
the logind session checks. Existing safety guards are unchanged; a
blocked or unknown acknowledgement is nonzero, with no retry. After a
valid affirmative host acknowledgement (even if the SSH exit exchange
failed), the runner checks only the same literal address on fixed TCP
port 22. Three consecutive timeouts/refusals/host-unreachable observations
spaced by five-second waits within the 60-second window establish the
limited milestone shutdown_acknowledged_ssh_unreachable. A reachable TCP
endpoint resets the count, even if status authentication fails; an
unknown diagnostic resets the count too. A newly authenticated different
boot is a conflict, not successful shutdown. No raw boot IDs or
credentials are emitted. Timeout or missing acknowledgement remains
nonzero. The milestone is not an atomic observation or proof of physical
off: SSH service stop, firewall changes or network failures can produce
the same result. The task exits zero only for that explicitly named
milestone, retains the original accepted/host_acknowledged and
request_outcome fields, reports shutdown_observed=true and
ssh_unreachable=true, and leaves physical_off_verified=false,
power_state=UNKNOWN and state_verified=false. Never label a green task
as physically OFF. Even an acknowledged request may not complete;
verify independently before retrying.

Live validation after owner opt-in: save work, close Steam/Moonlight and
explicitly authorize one shutdown. Confirm the exact request outcome,
observation and physical power state independently; run status after
shutdown (UNKNOWN), then owner-authorized verified wake from cold.
An active encoder or other known blocker must still prevent shutdown.
Never start a second shutdown automatically. Phase 2 does not authorize
scheduled shutdown, compute dispatch, lease bypass or power cycling a
running job. Roll back by removing the gate and the three status
variables from the shutdown group only, retaining wake and status
configuration. No new host software installation.
