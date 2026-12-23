# Humboldt native deployment preparation and fixed ingestion job

This is a bounded, owner-installed deployment/runner path for the public-records research application. It does not create datasets, deploy the app, modify the MCP server or schedule jobs by itself. Do not run the legacy Humboldt VM bootstrap, OpenTofu apply, or historical Semaphore provisioning action.

## 1. Release and recovery preflight

Use the latest successful main-branch native build that contains this runner. Verify both published GHCR digest references and package pull access. Do not use the earlier base-only image for the new job; it does not contain humboldt_etl.native_job. Check for recoverable old dumps/configuration and document objects before creating an empty cluster. Preserve any recovery source.

Consult the live HomeLab storage and operations KB. Verify the intended NVMe/appdata snapshot and independent replication scope, capacity, and a safe recovery plan. Confirm the Humboldt app is absent and host loopback port 8780 is available. Create only the dedicated Humboldt parent and separate database/config datasets through the owner-controlled TrueNAS UI. The fixed fresh-install paths are:

- /mnt/NVMe/appdata/humboldt/database
- /mnt/NVMe/appdata/humboldt/config

Both must be actual mounted datasets with root-owned, non-group/world-writable ancestors. The database leaf must be empty before initialization. The config leaf must be protected from other users and shares. Do not change ownership or permissions of unrelated datasets. Never substitute an existing database volume.

## 2. Privately prepare and import the app

Review the complete immutable Git checkout before running it locally as root. Do not fetch-and-execute remote code as root. From that verified checkout, run the following on TrueNAS with the two actual approved image digest references in place of the placeholders:

    /usr/bin/python3 -I scripts/humboldt/prepare_native.py --db-image DB_DIGEST_REFERENCE --app-image APP_DIGEST_REFERENCE

This uses Docker Compose configuration rendering only (no daemon mutation). It generates three distinct random 256-bit passwords locally, validates the resolved images, the restricted research API entrypoint and credential, bind mount and port boundary, then creates a new protected directory:

    /mnt/NVMe/appdata/humboldt/config/deployment-v1

The files compose.json and legistar-policy.json are mode 0600, inside a mode 0700 directory. The Compose JSON is also valid YAML and contains secrets. Import its contents privately through the TrueNAS custom YAML app UI with application name humboldt. Do not paste either file into chat, GitHub, a ticket or task logs. Keep private recovery copies and restrict access to the replication destination. If preparation is interrupted, inspect the private output locally; never overwrite existing credentials blindly.

The helper expects the resulting Compose project label ix-humboldt, service labels db and api, a single bridge network with backend label and only these two containers, both healthy, the reviewed image IDs, the fixed database mount and loopback-only API binding. These are proposed native runtime expectations; verify actual TrueNAS behavior. A mismatch is a blocker, not justification to bypass the checks. Check actual mounts and health before proceeding. No public port or database host port is needed. The MCP query route is separate work.

## 3. Install the dedicated runner

Only after verifying the deployed app and establishing its backup procedure, install native_legistar_host.py from the reviewed immutable source as root, mode 0700, at:

    /mnt/NVMe/appdata/humboldt/config/deployment-v1/native_legistar_host.py

Use a dedicated non-administrative TrueNAS account humboldt-ingest with a functioning non-privileged shell for forced commands, no password login, no other keys, no admin/Docker groups, and no alternate Tailscale SSH path. Restrict its SSH reachability to the private runner path. Use the supported persistent TrueNAS account and sudo configuration; do not edit generated system files. Preserve the owner's existing administrator access and the other automation identities.

Grant passwordless sudo only for the exact command below, with no SETENV, wildcard or interpreter-only grant:

    /usr/bin/python3 -I /mnt/NVMe/appdata/humboldt/config/deployment-v1/native_legistar_host.py /mnt/NVMe/appdata/humboldt/config/deployment-v1/legistar-policy.json

Create a new dedicated Ed25519 keypair privately; verify the NAS host key from a trusted console. Add only the matching public key to the dedicated account with this exact restricted authorized_keys form (replace PUBLIC_KEY with the actual public key body):

    restrict,command="/usr/bin/sudo -n /usr/bin/python3 -I /mnt/NVMe/appdata/humboldt/config/deployment-v1/native_legistar_host.py /mnt/NVMe/appdata/humboldt/config/deployment-v1/legistar-policy.json" ssh-ed25519 PUBLIC_KEY

The forced command ignores arbitrary client commands and always invokes the same fixed job. Any invocation of that key can attempt the fixed ingestion operation, including outside Semaphore, so keep the key private and revoke it server-side if needed. Validate the account, key restrictions, no forwarding/PTY, exact sudo grant and denial of unrelated sudo commands. Do not invoke the forced job merely to test SSH before authorized ingestion. No Docker socket or host shell is granted to Semaphore or ChatGPT. The root-owned helper alone uses the local Docker socket for fixed inspections and the one guarded container operation.

## 4. Semaphore

Create a separate Humboldt Government Intelligence project (or a reviewed equivalent isolated project) and a single Python template, Humboldt - Legistar sync, using scripts/humboldt/semaphore_legistar.py from the reviewed repository. No extra arguments or prompts, no inventory/branch overrides, maximum one concurrent task; leave schedules disabled initially. Use the trusted reviewed branch, restrict who can edit it and the template, and record the approved revision. Provision the private variable group:

- HUMBOLDT_RUNNER_HOST: verified private NAS hostname/address.
- HUMBOLDT_RUNNER_HOST_KEY: trusted ssh-ed25519 public host key, without comment.
- HUMBOLDT_RUNNER_KEY_B64: base64 of the dedicated private OpenSSH key as a secret environment variable.

The task uses Python and an OpenSSH client. No DB credentials are given to Semaphore. The existing historical Humboldt provisioning action is not suitable for this native job. No automatic Semaphore project/template creation is included; owner provisions the single template, then the exact project/template IDs can be verified and allowlisted if needed without widening scope. Do not enable generic execution or an all-template wildcard. No MCP deployment is required for the initial owner-run task.

## 5. Execution and verification

The host checks root-protected policy, exact digest-qualified image IDs, application container health, exact database mount, loopback API port, single expected private bridge, and absence of another fixed-name job. The helper launches only the pinned app image, fixed module and 730-day public Legistar collection. It does not mount any host files or Docker socket in the worker. The worker has dropped capabilities, non-root UID, read-only root filesystem, limited temporary storage, 1 GiB memory, two CPUs and 128 PID limit. The ingestion password reaches only the job process via Docker environment, not SSH or command arguments. Docker administrators can inspect container environment; keep their access trusted.

The worker checks database/role identity and holds a session advisory lock across the collector. It reports only completion/counts. It refuses missing or malformed agenda item lists instead of silently replacing them with empty agendas. If the upstream service uses another legitimate response shape, investigate and test a narrow compatibility fix; do not disable validation blindly. Prior meetings may already have committed if a later request fails. The collector records a failed run when possible. A transport failure/timeout or unverified result does not prove zero writes or that the job stopped. Check for the fixed-name job and its audited run; do not retry, remove a leftover container, or clean up automatically. The fixed job name and runtime membership checks block overlapping launches. Other manual collector paths do not necessarily use this advisory lock; do not run them concurrently.

After the first explicitly authorized run, compare the task result with the loopback API's health, source and ingest-run information and spot-check real agenda items against official source URLs. Confirm counts, coverage dates, and repeated-run behavior. This is not a proof of comprehensive collection. Before recurring scheduling, confirm the backup, independent replica and isolated restore, verify live execution, check the upstream response shapes and error handling, and review the runtime duration. Schedule only the verified fixed template. Document capture, native S3 compatibility and storage recovery, GIS automation, OCR and the authenticated MCP query path are separate follow-ups.

## Rollback

Disable the template/schedule and revoke the dedicated key and exact sudo grant if needed, preserving unrelated accounts and tasks. Keep the app data, private configuration, published image references, object storage and recovery copies. Do not delete the app or datasets, change database passwords by editing Compose, or rerun preparation on an initialized cluster. Reconcile any interrupted job from live state and audited run evidence before authorizing another.
