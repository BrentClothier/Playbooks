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
