# Administrative MCP host execution candidate

PR 150 post-merge policy/adapter CI passed. This candidate adds an owner-local
root-only helper using fixed native midclt calls. No SSH grant, Semaphore write
template, automatic retry or production installation is included.

The documented TrueNAS v27.0 app.update method accepts a structured
custom_compose_config and is a job. The public TrueNAS API client documents
stdin JSON via a hyphen argument. These sources and the already verified PCTX
controller inform the implementation; they do not verify the installed
midclt's stdin behavior or the installed administrative app configuration.
References:
- https://api.truenas.com/v27.0/api_methods_app.update.html
- https://api.truenas.com/v27.0/api_methods_core.get_jobs.html
- https://github.com/truenas/api_client

Before granting execution, review exact source/CI, then owner-local read-only
commissioning: verify native version and API argument schema, benign stdin
JSON query, native job argument/timestamp representation, root-only helper
and all ancestor modes/ACLs, exact Backup/system persistent mount, and private
NVMe dataset, file layout and effective runtime. Install only the four reviewed
modules in the dedicated root-private directory with mode 0600; use Python
isolated mode. No arbitrary sys.path, writable imports, raw configuration,
secret output or generic RPC exposed. Confirm exact file hashes. Existing
read-only helper/account remains independent and unchanged. Do not provision
a write credential or run apply until commissioning and code review complete.

Owner-local operations are inspect, apply, status <exact plan ID> and finish
<exact plan ID>. Inspect is read-only and returns the current pin and a private
baseline fingerprint. Never publish the private fingerprint or plan ID. All
module/record/receipt paths are fixed. Native ACL or schema mismatch stops;
do not relax permissions or modify ACLs to make a check pass.

The future owner creates a root-private approval.json (0600) with the exact
plan and approval fields from the deployment policy, native_version,
native_contract_reviewed=true and owner_review containing exactly
exact_main_push_success, registry_digest_verified,
private_config_recovery_reviewed, recovery_reviewed, release_reviewed and
maintenance_exclusive, each true only after separate evidence review. These
are owner attestations, not automated registry/CI queries. Candidate and
previous image must already be cached and matched to exact digests. Staging
a candidate is separate from applying it. Plan expiry remains 15 minutes.
No remote caller may create or edit this record.

Apply holds the receipt lock, rechecks baseline and active native jobs,
durably writes PENDING with private target bindings and the latest native job ID,
then makes exactly one
app.update request for homelab-mcp. The image-only candidate preserves the
entire saved Compose configuration and passes it via stdin, not process
arguments. A submission timeout/unknown outcome leaves the durable fence;
do not retry or remove receipts. Native UI is the independent recovery path.

Status checks the exact job ID returned by the local submission (strictly newer
than the pre-submission watermark), method, app, argument shape and times.
Structured job arguments must match the full target config hash when visible.
Owner read-only commissioning on TrueNAS 27.0.1 confirmed a previous successful
structured app.update job masks the custom_compose_config value with asterisks.
Only that bounded all-asterisk representation with the exact single update field
is accepted as MASKED_CONFIG, not as proof of the original argument contents.
The locally bound target hash and independent actual saved/running target,
cached image identity, private file identity and content hashes, runtime
settings and recovery preflight remain mandatory. Unexpected masking shape,
changed visible arguments, unavailable evidence or target mismatch fail closed.
No redaction bypass, no claim of full argument verification when masked.
No receipt migration: older incompatible bound receipts fail closed; the owner
must inspect local state before installing this revision. Never remove receipts. Runtime settings
are deliberately strict; image default environment changes may block
completion. No automatic rollback, receipt deletion or bypass.

Finish requires a separately root-owned functional-review.json containing
exact plan_id, job_id, runtime_fingerprint, reviewed_at, admin_connector,
pctx_connector and unaffected_services. Owner must independently test actual
connectors and unaffected services, then record the review, no more than
15 minutes old. The helper rechecks the actual target before marking COMPLETE.
No claim of full functional testing from a running container.

Rollback is a separately approved exact reverse of a completed prior receipt;
failure/uncertainty may require manual owner recovery rather than this
workflow. The same host is not host-failure redundancy. Local locking cannot
prevent external native UI writes; no concurrent maintenance. No live
deployment or rollback has been attempted. No MCP image build or tool refresh.

Owner commissioning confirmed version detection, stdin JSON transport, native
app.update job schema and historical date representation. Native submission
through this helper, credential boundary, deployment and rollback remain untested.


## Restricted Semaphore bridge candidate

The additional fixed host operation `remote-request` reads at most 72 bytes
from stdin until EOF. Only the exact ASCII lines `probe\n` or
`apply <64 lowercase hex plan ID>\n` are accepted. The probe runs the
existing observation and version checks, returns REMOTE_READY and does not
attempt submission. Apply compares the requested plan ID with the root-owned
local approval under the same receipt lock, then uses the existing guarded
single-attempt path. No remote status, finish, shell, path, RPC, approval,
image choice or review input. Keep status and finish owner-local.

The client scripts/truenas/semaphore_admin_mcp_deployment.py requires an
explicit operation (probe or apply), exact plan ID for apply only, and distinct
deployment host, pinned ed25519 host key and base64 SSH private key via
HOMELAB_MCP_DEPLOY_OPERATION, HOMELAB_MCP_DEPLOY_PLAN_ID,
HOMELAB_MCP_DEPLOY_HOST, HOMELAB_MCP_DEPLOY_HOST_KEY and
HOMELAB_MCP_DEPLOY_KEY_B64 respectively. Credentials and plan ID are private,
not command-line arguments or task output. The fixed remote account is
homelab-mcp-deploy, not the existing read-only preflight account.
Use a separate restricted Python template, no extra arguments or override,
no scheduled/automatic apply. Client accepts only exact expected response
schemas, prints only sanitized status/job ID and deployment_verified=false.
All ambiguous apply outcomes require owner reconciliation; no retries.

This is source-only, not an authorization to create a credential, SSH account
or sudo rule. Before any remote access, verify the exact installed module
hashes, protected import directory and all ancestors, root-controlled SSH key
authorization and startup/environment, no other authentication route, no
forwarding/PTY, exact sudo argv, and no caller-controlled shell or sudo options.
The proposed fixed forced-command target is the root-private host helper in
isolated Python mode with only the remote-request argument, wrapped by a
bounded host timeout. Review exact installed sudo/sshd configuration and
negative tests before granting it. First test the probe and rejected apply
with no local approval, then separately authorize a single reviewed release
with a fresh plan. Never make owner approval writable by Semaphore. A remote
connection or timeout failure is not evidence that no job was submitted.
No live deployment or rollback test yet.


## Deployment credential integrity (candidate, after task 48)

Owner commissioning of the fixed deployment bridge succeeded on the actual
host: restricted sudo probe, SSH forced-command replacement, unapproved apply
rejection, explicit forwarding and PTY denial. Semaphore template 8 task 48
completed REMOTE_READY with submission_attempted=false. No app.update was
authorized. The earlier client errors were invalid Base64; the corrected
single-line value worked after PR 155. Never print the private key.

The installed TrueNAS account middleware reads sshpubkey from the home
authorized_keys file, not the account datastore. update_sshpubkey leaves an
omitted/unchanged value alone, deletes the file for an empty value, and rewrites
changed values with service-user ownership (including recursive .ssh mode/ACL
changes). Owner observed the file removed after saving the sudo rule. The
manually installed, root-controlled key worked after exact restoration.
Do not edit the deployment account through the UI without first disabling
its remote access and reviewing the consequences. Do not automate repair,
patch middleware, or assume a reboot/upgrade preserves this configuration.
Recommission after any account, SSH, sudo, storage or OS change.

Before installing this revision, independently verify the existing restricted
public key against the owner-held generation fingerprint, and observe the
actual source IPv4 address of the successful Semaphore SSH session and its
local destination (port 22). Create a new root:root 0600
credential-reference.json in the existing root-private deployment directory:
exact fields public_key (one generated ssh-ed25519 public key line with the
semaphore-admin-mcp-deployment comment), fingerprint (the independently
recorded SHA256 fingerprint), peer_address and local_address (observed
canonical IPv4 addresses). No private key, arbitrary path or command. The
reference reconstructs the exact restricted authorization line for owner-local
manual recovery; never write it automatically from observed live authorization.
Keep this record private and retain a protected independent recovery copy.
Do not publish key material, fingerprint or network addresses.

The owner-local credential-check operation and the remote probe now require
the reference, root-controlled home and startup files, exact single forced
authorized key with independently bound fingerprint, no extra home/.ssh files,
trivial ACLs, matching native mount/path/inode, exact UID/GID and supplementary
group inventory, locked password, native password flags and exact sudo rule.
The owner-local credential-check prints CREDENTIAL_VERIFIED only on success.
It does not create approval or write permissions. The existing remote probe
response is unchanged. Both local and remote apply perform the check twice
under the existing receipt lock, including immediately before durable
pending creation. Local inspect/status/finish remain available for recovery.
No extra sudo command or SSH grant is needed. Bootstrap also rejects unexpected
files, bytecode, packages, symlinks, and writable/non-root import inventory;
only reviewed modules, private named records, receipts directory and
non-importable numbered module backups are allowed. Stage updates outside the
import directory or remove the staging file before invoking the helper.

The sudo output parser intentionally matches the exact effective rule and
previously observed explicit defaults. The sshd -T checks evaluate the
on-disk effective settings at loopback and the owner-recorded peer/local
address pair (port 22, no DNS lookup); they do not attest a running daemon,
all possible Match contexts, compiled defaults, arbitrary PAM behavior, or
every other auth path. Verify the effective running policy and exact
commissioned access with owner-side positive and negative tests. A changed
peer, unexpected output/ACL, missing record, account edit or unsupported
schema fails closed; investigate rather than relax the guard. SSH key
restrict and root ownership remain the actual access boundary. The check
cannot prevent a privileged administrator from replacing that boundary,
nor guarantee against concurrent root changes. Actual application update and
rollback remain untested. No image rebuild, permission change, auto repair,
new schedule or production deployment in this PR.


## Owner-local reusable commands (December 31 commissioning follow-up)

Historical "untested" statements above are superseded for the original
controller: the owner completed deploy, exact reverse rollback, and reapply
using independent Semaphore tasks 51/52/53 and native jobs 54218/54255/54290.
All three receipts were owner-confirmed COMPLETE; both connectors responded,
ten applications reported running and three pools online after each operation.
These were bounded observations, not exhaustive endpoint or disaster recovery
tests. The owner restored the environment to probe with no plan ID.

The new candidate commands are local-only and require the same root-owned
isolated controller and a real controlling terminal. They do not submit any
application update or change the SSH protocol, sudo grant or remote client.
Install the reviewed exact host module only after CI and owner review; retain
the previous module. No image rebuild or tool refresh is required.

For each release, independently verify exact successful main-push workflow,
commit-tag registry digest, cached images, native contract, release changes,
recovery evidence and exclusive maintenance. Keep Semaphore in probe while
preparing. The CLI deliberately does not infer registry or CI success from
user-supplied metadata: the owner must review that evidence before typing
the confirmation. Use exact digest, not a mutable tag.

    /usr/bin/python3 -I /mnt/Backup/system/admin-mcp-deployment/admin_mcp_host_execution.py owner-prepare deploy IMAGE_DIGEST_REFERENCE RELEASE_COMMIT WORKFLOW_RUN

For rollback use the same syntax with rollback instead of deploy and the
previous release's exact image, commit and successful workflow run. The
target must be the exact reverse of the latest COMPLETE receipt. Reapply
is a new deploy, not reuse of a rollback approval.

The utility verifies credentials, host preflight, all prior receipts,
latest completed target, cached image identities and current configuration.
It creates a private same-dataset recovery bundle with saved Compose,
both private inputs and previous approval/review, verifies readback,
and fsyncs the evidence. It holds the receipt lock across review, rechecks
the baseline, private inputs, image identities, credentials and active
app.update jobs, then publishes a fresh 15-minute approval. Prior receipts
are never removed. The bundle is local to the host, not offsite. A declined
prompt may leave a private recovery bundle, not an approval. An interrupted
archive, expired unused approval, drift, unfinished receipt or missing review
blocks later preparation; reconcile explicitly, never delete receipts or
blindly rerun. The lock does not serialize unrelated native UI/root changes.

Copy the private plan ID directly to the fixed Semaphore environment,
set operation apply and run the existing template once through the
independent control plane. No arbitrary overrides or automatic retries.
If submission is ambiguous, reconcile native history from the console.

After successful native job and fresh independent admin/PCTX connector
checks and review of unaffected services:

    /usr/bin/python3 -I /mnt/Backup/system/admin-mcp-deployment/admin_mcp_host_execution.py owner-finish NATIVE_JOB_ID

This verifies the exact receipt/job and target before prompting for
CONFIRM REVIEW, rechecks runtime identity, writes the protected functional
review and invokes existing finish verification. No deployment is submitted.
If the job remains SUBMITTED, inspect later. REVIEW_REQUIRED or a pre-existing
unfinished review file requires explicit reconciliation. COMPLETE is
idempotent for the exact current approval and job. Finally return Semaphore
to probe and remove the plan ID variable, not the protected evidence.

These new local commands have not yet been commissioned on the live host.
The completed earlier lifecycle does not prove this utility's implementation.


## Owner-local single-approval release candidate

The owner wants routine deployments to require decisions, not manual transfer
of deployment metadata. The new `owner-release` command consolidates release
validation, candidate staging, recovery preparation, local approval, submission
and bounded native status polling. It does not use the active MCP tunnel to
deploy itself. This candidate uses the already commissioned native host
controller directly from the owner's root terminal, rather than requiring an
additional Semaphore environment edit or task launch. The existing restricted
Semaphore protocol is unchanged and remains available for separate commissioning
or recovery work.

The assistant supplies a complete command containing the independently reviewed
PR number, merge SHA, successful main-push workflow run, and **exact digest
from that run's publication log**. The digest is not inferred from a mutable tag
or merely from a successful build. The host checks the public GitHub API over
verified HTTPS without credentials or redirects: merged PR into main, exact
commit, fixed workflow ID, push event and branch, successful test and publication
jobs, and successful publication step. Unknown or changed schemas, rate limits
or unavailable network access stop the release. It pulls the exact commit tag
from the fixed GHCR repository and requires the reviewed digest and cached
image configuration identity to match. The prior running digest must remain
cached. A mismatched candidate is never executed; staging may leave an unused
cached image, which is not automatically removed.

Example for the pending PR 163 administrative release (after reviewed helper
installation, with no other maintenance and Semaphore left in probe mode):

    /usr/bin/python3 -I /mnt/Backup/system/admin-mcp-deployment/admin_mcp_host_execution.py owner-release 163 08bb299ff9a48762377b49081e18f96768e999a1 53094222680 ghcr.io/brentclothier/homelab-mcp@sha256:7faabd8bd63d57a7f9560daa8798f09b14e6054c234c087061dcd201233f755c

Only type APPROVE DEPLOY after reviewing the displayed exact release, protected
recovery bundle, recovery evidence and maintenance exclusivity. Declining never
submits a deployment. The existing approval lifetime, credential gate, receipt
lock, full Compose preservation, private-input verification and durable
pre-submission fence remain. The exact freshly approved plan is passed internally
to the existing local apply path; no plan ID copy, remote approval, extra sudo
grant, generic RPC, or new service. No automatic retries or rollback.

The command polls only the bound native job for a bounded number of checks and
prints sanitized state and job ID, not the private plan or runtime fingerprint.
SUBMITTED means still pending; VERIFY_REQUIRED means native success and target
verification, **not** end-to-end completion. REVIEW_REQUIRED or an interrupted
command requires explicit reconciliation, never another submission. Independent
external administrative/PCTX connector and unaffected service tests still must
occur, followed by the existing owner-finish JOB_ID confirmation; that attests
functional review, not a second deployment approval. Plugin Action refresh
remains owner-controlled where required. Automating independent functional-review
delivery is separate work; do not replace it with host-only container health.

This is a source/test candidate, not a deployed or live-tested helper. Install
only the exact reviewed merged module using the existing root-private staging,
hash verification and retained previous-module procedure. No MCP image rebuild
or tool refresh is required for this host-helper-only revision. Do not change
SSH/sudo credentials, import inventory, or receipt schema. The PR 163 image
remains undeployed until separately approved through the resulting workflow.


## Combined owner release and review (candidate)

After installing the reviewed helper, one owner-local command replaces the
two separate pasted commands:

    /usr/bin/python3 -I /mnt/Backup/system/admin-mcp-deployment/admin_mcp_host_execution.py owner-release-review PR MERGE_SHA MAIN_PUSH_RUN EXACT_IMAGE_DIGEST_REFERENCE

The existing release gate, approval, recovery bundle, single submission and
bounded poll are unchanged. If native job and exact target are verified,
the wrapper prints the sanitized VERIFY_REQUIRED status/job and immediately
enters the existing owner-finish path in the same terminal. Leave that
terminal open, obtain independent fresh external administrative/PCTX and
unaffected-service checks, then type CONFIRM REVIEW at the displayed prompt.
One paste, one deployment approval, and one functional attestation; no
second command in the normal successful case. It is not autonomous external
review: a supported independently authenticated review-delivery path has not
been established. Local runtime checks alone cannot attest external connector
reachability. Do not introduce remote finish/approval or grant writes to PCTX
to eliminate a prompt. A pending native job, interruption, failed check or
declined attestation retains the existing recovery/owner-finish procedure;
never resubmit. No changes to the remote probe/apply protocol, credential,
receipt schema, deployment policy or image required. The previous owner-release
and owner-finish commands remain supported.

For the HA immutable-binding investigation, the same reviewed root helper
provides a fixed no-argument, read-only local diagnostic:

    /usr/bin/python3 -I /mnt/Backup/system/admin-mcp-deployment/admin_mcp_host_execution.py owner-ha-identity-check

It checks VM 1 name/UUID format, exact expected single zvol mapping/device
inventory, runtime state, native ZFS GUID, default and explicit dataset
property query availability, GUID agreement and safety-property availability.
Returns booleans only; never returns source path, GUID, UUID, credentials or
private binding hashes. Native root-local API behavior may differ from the
MCP read account's permissions. Do not infer a pin or set recovery attestation
from this probe. No VM changes, pin publication, or receipt changes.
