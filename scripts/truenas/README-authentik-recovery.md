# Offline Authentik recovery (first increment)

This owner-installed helper is not an MCP action or a general-purpose root runner.
Do not grant SSH/sudo access to it or invoke it through the active MCP tunnel.
Run only from a reviewed commit and verify the installed file hash. It does not
start or stop containers or delete sources. Do not run during concurrent stack
operations; the owner must enforce a maintenance window.

1. Deploy the separately reviewed discovery action and verify source volume
   names, ownership, consumer counts, configured release and cached images.
   The helper intentionally refuses alternate volume names, nonlocal drivers,
   all container references (even stopped ones), PostgreSQL other than 16,
   a residual postmaster PID, symlinks, hard links or external mounts.
   If any check fails, investigate; do not weaken it or delete containers.
2. On the source management VM, create root-owned mode 0700
   /root/homelab-authentik-recovery. Privately populate root-owned mode 0600
   runtime.json with the original PG_DB, PG_USER, PG_PASSWORD,
   AUTHENTIK_SECRET_KEY, AUTHENTIK_VERSION, and POSTGRES_IMAGE
   (exact verified postgres repository digest, already cached). Preserve all
   other original deployment settings and Authentik media/templates/certificates
   separately. Never put actual values into Git, chat or command arguments.
   This helper does not obtain secrets from Portainer or certify completeness.
3. Run the installed helper locally as root with the sole argument capture.
   It reports sanitized success, byte count and a bundle name. The source-host
   archive is not independent protection. GNU tar preserves numeric ownership,
   ACL and xattr metadata; archive validation is not database consistency proof.
4. Privately copy the entire named bundle via an independently authenticated
   owner-controlled transfer into the root-owned mode 0700 directory
   /mnt/Backup/system/authentik-recovery on TrueNAS. Preserve private modes.
   Do not use a world-readable NFS share. Verify the manifest identity against
   the original via the trusted transfer path; hashes alone do not authenticate
   an attacker-replaced manifest.
5. On TrueNAS, run the reviewed helper locally as root with verify-backup
   followed by the exact bundle name. This verifies the independent dataset
   mount, private file modes, checksums and basic archive structure. It does
   not verify a successful PostgreSQL restore or full Authentik recovery.
6. Keep the original VM and volumes. A subsequent isolated restore helper
   must use a matching pinned PostgreSQL image, no published network ports,
   no source mounts and a fresh scratch data directory; generate a logical
   dump and restore it into a second isolated database before deploying.
   Do not treat physical archive verification as permission to format the host.

No changes to the current backup runner sudo policy or MCP deployment are needed
for this local helper. Later automation must use separately reviewed,
fixed-purpose operations and private configuration. Source recovery,
independent verification, database restoration and application cutover are
distinct gates.

## Isolated restore test

Install authentik_restore_test.py beside authentik_offline_recovery.py in a
reviewed root-owned directory. Owner creates a dedicated canonical mounted
POSIX scratch dataset at /mnt/USB_Storage_Space/appdata/authentik-recovery,
root-owned mode 0700, and a root-owned mode 0700 authentik-logical directory
under the independent Backup/system dataset. Ensure sufficient free space for
two database copies and logical dump. Verify the exact source PostgreSQL
image digest is cached on the NAS. Run locally as root using Python with
isolated import path (trusted script directory only), the restore-test
operation and verified bundle name. Do not grant generic sudo or remote
execution. The helper starts two network-isolated disposable scratch database
instances, produces a custom logical dump, restores it, compares exact public
table names and row counts and publishes the tested dump without overwrite.
It removes only its own exact labeled scratch containers and temporary data.
Review any leftover scratch resources after failures; never prune globally.
The test does not validate original ownership/grants, external schemas, MFA,
application login, signing material, or client connectivity. Unit tests are
not an end-to-end live database test. Do not retire the source on this basis.
