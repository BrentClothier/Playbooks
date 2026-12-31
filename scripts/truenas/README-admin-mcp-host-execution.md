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
