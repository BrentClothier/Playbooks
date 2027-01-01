# Model Access to the HomeLab Knowledge Base

## Problem

Putting documentation in Git is not enough by itself. A model does not
automatically know that it should open a particular repository path, and model
memory should not be treated as the durable source of HomeLab operating intent.

## Retrieval contract

The HomeLab MCP advertises server instructions that tell compatible clients to
consult the KB when a task depends on:

- architecture intent;
- migration state;
- safety rules;
- known exceptions;
- storage/backup policy;
- prior incidents;
- project history.

The MCP exposes three read-only tools:

- `homelab_kb_index` - discover allowlisted documents;
- `homelab_kb_search` - search the KB for task-relevant context;
- `homelab_kb_read` - read a specific document.

The tools fetch current public-safe content from
`BrentClothier/Playbooks/docs/homelab`, so normal KB edits do not require
rebuilding the MCP image.

## Authority rule

Use the two information planes differently:

- **Live APIs:** what is running, healthy, stopped, using resources, or failing now.
- **Knowledge base:** why the environment is designed a certain way, what the target state is, and which operational constraints must be preserved.

When they conflict about runtime state, prefer live APIs. When a live API does
not explain intent, consult the KB rather than guessing.

## Security

The KB is public-safe and is not a secret store. Models must not expect it to
contain credentials or request that secret values be added for convenience.


## Migration diagnostic tool coverage

Newly proposed MCP actions that read Proxmox guest configurations, migration status, backup outcomes, redacted task logs, ZFS pool summaries, and storage content may appear only after the server revision is deployed and the workspace Action control is refreshed. Distinguish these API projections from actual ZFS dataset inventory, NFS export inspection, PBS restore evidence, and future TrueNAS API integration. When an action is unavailable in the current conversation, use available live APIs or ask for narrowly scoped read-only output; do not manufacture results.

## UniFi Protect sensor tool availability

Following the HomeLab MCP Protect integration deployment and workspace
action refresh, `unifi_protect_sensors` and `unifi_protect_sensor` are
available as read-only actions. The current server configuration can reuse the
existing UniFi Network API key when dedicated Protect values are unset.
Confirm availability and authorization with live MCP calls: the Network API
working does not prove the Protect API grants sensor access.

Protect list responses may include environmental measurements, motion,
contact and battery information when supported by the sensor. Treat missing
or null fields as unknown rather than healthy. In particular, smoke/CO listener
battery and connectivity do not verify functioning fire or CO detection.

Live sensor names, IDs, home locations and readings belong in live responses,
not in this public KB. For later changes distinguish a deployed server
implementation, the app's approved tool snapshot, and guidance in the
independent bundled/standalone skills.

## ChatGPT action refresh

ChatGPT workspaces keep a frozen snapshot of an approved custom MCP app's
available tools and input schemas. Adding tools to the live HomeLab MCP server
does not automatically add those actions to an already approved ChatGPT app.

After adding or changing MCP tools:

1. verify the new HomeLab MCP image is deployed and healthy;
2. in ChatGPT Workspace settings, open Apps and locate the HomeLab/TestApp app;
3. open Action control and choose Refresh to scan the live MCP server;
4. review the diff and enable the new read-only actions as appropriate;
5. publish/save the updated action set if the workspace UI requires it;
6. start a new chat and verify the new actions are visible.

For a draft/developer app, use its manage/edit flow and rescan tools rather
than assuming a new chat will refresh the action schema.

This refresh requirement is a ChatGPT app-registration concern, not a reason to
redeploy the HomeLab MCP again when the live server already exposes the tools.

## Connection, plugin, and skill maintenance

The Test App plugin reuses the existing TestApp connection and includes a bundled
Test Operations skill. The original app-backed integration and standalone skill
remain separate; the bundle is a snapshot, not a live reference to the standalone
skill. Update both guidance copies deliberately when the same operating rules
should apply, and verify their saved contents rather than assuming synchronization.

Keep these maintenance layers distinct:

- KB text changes update operating context without rebuilding the MCP image.
- Skill/package changes update model guidance, not the backend or its approved actions.
- MCP tool/schema changes need server deployment plus the action refresh above.

Preserve the existing connection, plugin identity, and audience during guidance
updates. Do not create a new connection, broaden credentials, or remove the
original integration to refresh a skill. Private plugin visibility does not mean
personal-account isolation; workspace administration still applies. Keep workspace,
plugin, connection and tunnel identifiers, secrets, and private network details
out of this public KB.


## Identity diagnostics and migration writes (November 29, 2026)

PR #51 adds bounded read-only OAuth2 provider, scope mapping, user verification boolean and event summaries. Owner reports redeploy/action refresh; new actions were not visible in the existing chat. Verify discovery in a fresh chat first; if absent, inspect production image publication and workspace Action control rather than blindly redeploying. Existing provider metadata access works. Do not report new reads as tested until called. TrueNAS has fixed opt-in catalog/custom creates and narrow dataset/snapshot/lifecycle operations; consult automation.md, README-admin.md and live tool schemas. No general update, delete, arbitrary RPC, shell or credential exposure. An enabled profile is not permission to execute it.

## Home Assistant monitoring (December 1, 2026)

PR #59 merged and the owner deployed the commit-pinned native HomeLab MCP image, preserving the existing tunnel. Live calls through the refreshed TestApp action set verified authenticated Core configuration, the complete loaded-component inventory, and all six standard backup telemetry entities. An unallowlisted sensor read was correctly rejected; eleven owner-selected Enphase sensor reads subsequently passed. Home Assistant on TrueNAS is an intended always-on guest; stopped legacy Proxmox instances are not outages.

Use `homeassistant_health`, `homeassistant_components`, `homeassistant_backup_status`, and `homeassistant_sensor` for bounded read-only monitoring. Loaded components do not establish individual device/integration health. Backup telemetry does not prove remote destination copies or recoverability. Include Core and backup freshness in routine health assessments; treat missing or renamed entities as unknown. The owner configured daily 03:00 local-time automatic backups with seven retained local backups and a dedicated TrueNAS SMB destination; verify destination retention, successful scheduled copies and restores separately. The owner reported a successful manual backup.

Private runtime variables: `HOME_ASSISTANT_URL` (verified HTTPS origin), `HOME_ASSISTANT_TOKEN` (dedicated non-admin long-lived token), and `HOME_ASSISTANT_SENSOR_IDS` (exact optional comma-separated sensor/binary_sensor IDs, empty by default). The token is not intrinsically read-only: the MCP backend enforces fixed GET targets and bounded projections, with no service calls or generic proxy. Do not expand permissions to fix monitoring errors; never expose the token, sensor identifiers, private URLs, or telemetry in this public KB. Tailscale HTTPS is private; no extra tunnel or permanent container required. Preserve the existing app identity, and never redeploy it through its active tunnel.


## Home Assistant diagnostics (December 1, 2026)

PR #60 merged (25c687daff561225b6925973136bd4c57d8a8b89); owner deployed the verified digest-pinned image via TrueNAS with the existing tunnel unchanged. All ten Home Assistant actions became visible after a second Action control refresh; all six new actions passed live testing, including all four log sources. Existing Core monitoring remains functional. Image publishing uses the full commit SHA as tag, not a shortened sha-prefixed tag.

New fixed reads: `homeassistant_logs` (source core, matter, thread, supervisor; 2–200 lines); `homeassistant_app_health` (matter or thread); `homeassistant_integration_health`; `homeassistant_repairs`; `homeassistant_supervisor_health`; `homeassistant_network_diagnostics`. Logs are bounded classified signals, timestamps and CHIP error codes, NOT raw log messages. No arbitrary routes, service calls, shell, configuration exports, Thread datasets or device controls. Do not infer health from absence of matching signals; correlate recent timestamps and request bounded additional evidence if needed. Integration loaded and app started are distinct from successful commissioning.

Separate optional `HOME_ASSISTANT_DIAGNOSTICS_TOKEN` is stored in the existing private environment file; owner created a dedicated administrator account and token for privileged log, Supervisor and network reads. The upstream credential is administrator-level, NOT intrinsically read-only; the backend constrains its use to reviewed read targets. Retain the existing non-admin monitoring credential for ordinary reads, keep secrets out of chat/Git, and independently revoke diagnostic access if no longer needed. No new tunnel or generic API proxy. Do not promote monitoring account or bypass denied operations.

Live check: Matter Server 9.3.0 and OpenThread Border Router 3.4.0 started, Supervisor 2026.11.0 healthy/supported, all 18 config entries loaded, no repair issues reported, primary Ethernet IPv6 ready with link-local and other-local addresses, no reported IPv6 gateway, mDNS default. All four log sources returned classified results. This is a historical snapshot, not proof of current mesh, LAN multicast or device connectivity.


## Matter and local-network diagnostic extension (proposed December 1, 2026)

The read-only extension adds Core configured HTTP port/SSL and Docker IPv6
option projections via fixed Supervisor GET targets, and expands classified
logs with Thread role transitions, multiple infrastructure links, operational
discovery, missing addresses and commissioning stage signals. A success status
of zero or a configured timeout is not a failure. A discovery event is not
proof of a completed or failed session. No raw logs, datasets, keys, device
setup codes, registry configuration or arbitrary API calls are exposed.

The official UniFi WLAN list/detail and ACL list reads return bounded
network references, available multicast/mDNS and isolation flags, and ACL
summaries; existing network detail also projects reported IPv6 configuration
and isolation/mDNS flags. Unknown fields remain unknown. Site-wide mDNS
service scope, actual RA delivery, client-side permissions, packet forwarding
and effective policy evaluation are not established by these APIs.
Do not use undocumented legacy endpoints or request broader credentials.
Existing client uplink/IP observations are not full path tracing.

Incident lessons: Android local-network permission denial can mimic a LAN
outage; verify browser navigation rather than search results, application
permissions and the actual configured HTTP port before changing networking.
OTBR may report multiple infrastructure links when border routers reside
on distinct VLANs; router role alone does not establish infrastructure-side
reachability. Preserve Thread credentials and working private HTTPS access.
The owner confirmed local browser access after permission changes; successful
Matter commissioning has not yet been demonstrated.

This section describes candidate source changes only. Verify CI, image
publication, owner-controlled deployment and Action control refresh separately.
Do not self-redeploy the active tunnel or publish private incident logs.


## Read-only diagnostic coverage policy (December 2, 2026)

Owner requests comprehensive routine read-only operational visibility by
default, with less repeated case-by-case approval. Prefer reviewed fixed reads
and least-privilege upstream roles; cover all nonsecret operational data that
the supported APIs can safely return. Enable new reviewed read-only actions
in the existing app's Action control after deployment. This is not a grant of
arbitrary RPC, shell, credential access, raw configuration exports, private
key material, Thread dataset TLVs or write privileges. Some upstream admin
credentials remain write-capable; MCP must enforce bounded read targets.
Distinguish a missing server implementation, missing approved tool schema,
missing upstream authorization and an API that simply lacks a capability.

PR #61 was owner-deployed and all five new configuration reads verified live
on December 1. Earlier candidate-only language above is superseded for that
release. New candidate reads: TrueNAS VM device type and safe NIC/USB
configuration via existing vm.query; HA Core-selected network adapters and
address prefixes via network WebSocket; HA stored preferred Thread network
metadata and active local OTBR PAN correlation via fixed thread/list_datasets
and otbr/info commands. The last upstream response contains credential TLVs:
project only the reviewed metadata, never return or persist TLVs or raw
identifiers. PAN match does not establish exact credential equality or reachability.
No new credentials should be needed if existing diagnostic grants are intact.
Actual HAOS kernel routes, neighbor tables, RA delivery, packet captures,
mesh topology and gateway-wide mDNS configuration remain coverage gaps;
evaluate a dedicated fixed-function diagnostic agent if supported APIs do
not provide these. Do not install a privileged generic shell endpoint.
TrueNAS host routes are already readable, and a macvtap interface was observed
consistent with the HA guest NIC. Host routes do not prove guest routes or
multicast behavior. Use local recovery access before any network changes.
Source/CI/deployment/action-refresh/live validation remain distinct.


## Reviewed maintenance extension (candidate, December 7, 2026)

Owner requested reusable controlled-write maintenance to reduce routine
manual backup and application update work. The RomM profile is the first
candidate: read-only profile, backup and update preflights and tracked job
status; fixed existing backup invocation, exact current Compose/image/mount
comparison, fresh tracked backup requirement, five verified recovery
snapshots, and pinned RomM 5.4.1 to 5.5.1 application-only image change.
MariaDB remains on 13.0.2. Explicit private profile opt-in, current request
authorization, exact confirmation, and separate existing admin credential
required; no arbitrary command, configuration, job, target, rollback,
secret output or self-redeployment. See README-admin.md. Verify CI, image
publication, owner deployment, Action control refresh and live preflight
separately. Installed script integrity, release configuration compatibility,
archive restore and application function are not established by metadata.
No production update or backup invocation has been performed by this source
change. Extend reviewed profiles rather than expose generic admin execution.


### RomM maintenance live preflight (December 7, 2026)
Owner deployed PR #63 and refreshed the six maintenance actions. The profile was enabled; exact private Compose and runtime image/mount comparison and snapshot dataset accessibility passed. Backup cron identification failed, so no job or update was submitted. Historical installation used the appdata backup-runner helper and non-isolated Python command; PR #64 (6e66e8f139faa2da5a01443432799916c0873013) matches that fixed reviewed helper and its isolated variant, retains metadata checks, and returns bounded diagnostic codes. CI passed and PR merged. Verify new image publication, deployment and live preflight before executing; no release-specific private config review or fresh tracked backup yet. Existing scheduled backup metadata does not prove restore integrity.


### RomM maintenance outcome (December 7, 2026 Pacific)
PR #64 was owner-deployed; live cron preflight VERIFIED. The fixed RomM backup job succeeded, fresh archive metadata was verified, all five recovery snapshots were verified, and the tracked 5.4.1 to 5.5.1 update succeeded at 100%. Runtime confirmed RomM 5.5.1 and unchanged MariaDB 13.0.2 running; owner subsequently confirmed RomM works. No checksum or restore test of the fresh dump, nor comprehensive save/playback test, was demonstrated. This is dated evidence, not standing permission or a generalized upgrade capability. Existing exact one-shot maintenance profile is not reusable for arbitrary target versions. Extend reviewed bounded profiles and read-only archive/snapshot count diagnostics; never self-redeploy the active tunnel, expose arbitrary shell or broaden file access. The native TrueNAS Data MCP is a distinct candidate file-access service, not a substitute for our infrastructure control plane; no new integration enabled.


## December 9, 2026: new plugin permissions navigation

Owner-provided screenshots show the new workspace Plugins interface without the former Manage Legacy Apps entry. In this workspace the verified refresh navigation is Workspace settings > Plugins > workspace-specific catalog > existing TestApp > Permissions > Tools > Refresh. Search for the new exact action, verify enabled, save if required. Keep Dynamic tools disabled; do not recreate/migrate the connection or enable unrelated tools just to refresh. The UI grouped existing tools under Write tools even though many backend actions are read-only; treat the UI label as classification, not authorization or proof of write semantics. Review read-only annotations separately. Other workspaces may still display legacy navigation.

PR #68 (merge 285ed92faf1e02cc804cf4c7f2d81860153b9ef5) passed CI and production build; owner deployed and live container inventory confirmed the published digest and existing tunnel running. The new truenas_snapshot_summary action became visible following the Permissions > Tools refresh, confirming action discovery. Its first live call failed at pool.snapshot.query (sanitized API rejection), while the existing small truenas_snapshots call succeeded. Do not redeploy blindly, expand permissions, or claim aggregate results verified. Diagnose fixed query compatibility and preserve transport limits; after a corrected image is deployed and live aggregate results match an independent count, add to existing Health Watch without changing cadence. No production storage changes.

## December 9, 2026: aggregate snapshots and database restore evidence

PR #69 corrected snapshot query compatibility; owner deployed and live aggregate inventory matched independent count (13,661). Health Watch includes aggregate diagnostic; retain existing bounds and non-atomic caveat. PR #70 is owner-run retention preview only, no deletion. PRs #71–72 are owner-run isolated logical restore and weekly wrapper, not remote execution permissions.

PR #73 merged at 03fc4216739ade1f46e8e453215c2cc78dd12b67, production image published and owner deployed; live inventory confirmed running MCP image sha256:3c966e4f2af8e19c0dcba72ef846b448ad0235f5e6d865d5f7bb61803e6007e5 and unchanged tunnel. New truenas_database_restore_evidence(app) visible and live verified for semaphore, romm, authentik, mealie, matching owner-run Dec 9 successful restores. No additional refresh was necessary in that chat. Reader uses only existing dataset query, stat and listdir against fixed private markers/report metadata. No file downloads, arbitrary paths, contents, database credentials, new RPC methods, writes or restore execution. Latest attempt and last success are separate. Unsafe metadata, duplicate/changed markers or publication mismatch are unavailable/inconsistent evidence. Does not prove actual scheduled execution, independent restore, archive still available, application startup or original grants. Cron ID 6 Sunday 07:00 enabled; first scheduled run unverified. Existing Health Watch daily automation now contains both snapshot and per-app restore checks; verified saved prompt and enabled schedule. Do not create duplicate automation, self-redeploy or broaden permissions. Use current live evidence rather than this dated baseline.

## December 10, 2026: verified MCP deployment and gaming preflight

PR #74 RomM 5.5.2 fixed maintenance passed live; PR #75 supersedes its MCP image. PR #75 merge 230af3a25505ac91f93698e8b0904276b38e3cc0, diagnostics and build CI passed, production image sha256:2b7f7d0c6b203f70d902d48cb86be7c75d0537cfcdee54ef871a73d8ec7de948 matched live running container after owner redeploy; tunnel unchanged. All nine NAS apps reported RUNNING. Both semaphore_gaming_power_preflight and semaphore_prepare_gaming_power_templates are exposed. Live read-only preflight returned PRIVATE_GROUP_REQUIRED for both in project 1, tasks_started=false. This verifies deployment, action visibility and metadata access, not credentials or remote execution. Create-only action gated by private opt-in flag and fixed confirmation; validates native HTTPS, reviewed repository, groups and template settings, no overwrites/execution/allowlist edits. Existing exact task permissions remain separate. No generic shell or template CRUD. See automation.md for required owner provisioning and verification. Do not self-redeploy. File MCP intentionally disabled; infrastructure MCP remains distinct. Knowledge base content changes do not require rebuild.

### December 10 follow-up: power execution verified

Templates 4 (wake) and 5 (shutdown), project 1, are verified and execution-allowlisted. Task #10 shut the workstation down (owner physically confirmed despite ambiguous SSH/task result); #11 wake succeeded and owner confirmed full Mint boot. PRs #76–78 update host helpers; PR #79 changes only the Git-backed Semaphore client and docs, tests passed, merged 881336c27e9fb5d80c39f7cafb00bbe5cecd4342; updated reporting not live-tested. No new MCP build or action refresh needed. Owner reports provisioning flag disabled, temporary key copies removed and manual redeploy; read-only preflight succeeded afterwards. Do not invoke create action to test denial. Effective flag and key removal not independently inspected. Preserve exact scopes and fixed arguments; consult automation.md before each authorized power operation. No scheduled shutdown, unrestricted shell, or expanded credentials.

### PR 84 native update diagnostics (December 16, 2026)
Production build and owner deployment verified; MCP image sha256:42ac3be44532505a1b377316d161e97d495b4d37d13f05b9d64731af52a9fd47, unchanged tunnel. Owner refreshed tools; truenas_image_updates is exposed and live query passed. Local image flags may include unused images: after moving PostgreSQL to 16-trixie, the old 16.16-trixie image remained flagged while app update list was empty. Compare exact current service refs and remote manifests; no update flag does not establish newest upstream release. No pulls, writes or privilege expansion in this action. Snapshot write for a database dataset was denied by backend scope; owner performed the reviewed snapshot in UI/shell without expanding access. Existing create and maintenance profiles remain fixed historical contracts, not rolling-update tools.

## December 16, 2026: NVMe pilot and PR 87 live deployment

Current production MCP image ghcr.io/brentclothier/homelab-mcp@sha256:05f116dd81a02feee8b013ed41d842348d0e794bc4538c445bb37b48de9115cb; merge 4c1c6c809c14960d53886b30ec9a74cebfc99ec5. PR CI passed and push workflow 49937625638 test/build-and-push succeeded; image digest matched owner-redeployed running service and tunnel remained pinned. Existing actions truenas_nvme_preflight, truenas_nvme_step, truenas_nvme_status exposed; no signature changes or refresh needed for this release. Status live returned SWITCH job 979 SUCCESS, RUNNING, target_running=true, post_migration_backup_verified=false. Legacy receipt retained. PR 87 adds exact user-value hash for new receipts only, excludes four explicit reserved generated top-level keys, rejects nonempty generated certificate/volume maps and malformed context, preserves pre-switch full hashes. No arbitrary ix_* filtering or legacy receipt weakening. Old mismatch cause unproven. Positive post-migration backup evidence and future normalized automatic start not yet live-tested. Pilot requires explicit opt-in, exact action confirmation and app/snapshot allowlists; owner temporarily enabled qBittorrent admin scope. Remove temporary flag/scope after operation by owner redeploy, without affecting unrelated permissions. Never call generic start to bypass pilot guard or redeploy active MCP from itself. No new writes authorized by status. Consult automation/storage-backups for recovery boundaries.


## December 18–19, 2026: snapshot retention audit

PR 93 merge f2ca9067f863115921f6bde35cb8bfe1e4b77969, production image sha256:a297965110b6a007be24ff8fc6a4b9f2d197b8a224ad6f1e901a1edbe786bc74, owner redeployed and refreshed. Live inventory confirms new MCP image and unchanged running tunnel; read-only truenas_snapshot_retention_audit exposes optional exact-dataset candidate pages. Complete audit verified policy, retention annotation and recent common bases but omitted native dependency properties; candidate selection fails closed. Owner independently supplied native ZFS dependency checks, approved manifest and performed one-time exact-name cleanup, then live audit verified counts and subsequent replication. See storage-backups.md. No snapshot deletion MCP action, no expansion of backend permissions, no automatic property writes. Existing Health Watch prompt updated to include retention audit without cadence changes; distinguish saved configuration from actual next run. Future snapshot task changes require native retention preservation preview and explicit review. Do not enable generic RPC or use a private method to bypass permissions.

### December 18–19 guarded operations follow-up

PR 91 merged c8295443df182e7f673a5f60fff94c653952291d; fixed Authentik catalog patch preflight/step/status deployed and live exercised through COMPLETE. Exact next upstream patch, fixed profile, explicit owner opt-in and confirmation, tracked independent backup, recent restore/replication evidence, snapshot leaves, exact target and post-backup checks; no arbitrary writes/retries. See operations.md. PR 93 supersedes that image; no general snapshot deletion or native expiry-property write tool. qBittorrent temporary pilot opt-in disabled live, owner reports admin scope removed; effective allowlists not independently inspected. Treat all historical deployment checkpoints as dated; discover tools and read current live status. Health Watch includes read-only retention audit; no cleanup execution authority.

## December 20–21, 2026: updated capability checkpoint

PR 95 fixed rolling read-only diagnostics and opt-in routine backup profiles (Semaphore/RomM); PR 96 updated reviewed image evidence and restore tooling. PR 97 deployed fixed Audiobookshelf migration actions truenas_abs_nvme_preflight/step/status; owner-approved stages completed, target running and independent backup verified. Live opt-in disabled after owner scope cleanup/recreate. Do not rerun completed receipt or use generic start to bypass a guard. Current read-only status remains available. Routine backup preflight passed for RomM but profile disabled; owner ran local reviewed backup helper and existing cron tasks. No general-purpose on-demand snapshot/cron execution action, no unrestricted shell, no arbitrary SQL or Authentik writes through MCP. Owner performed case-specific issuer repair with backup and exact account match; no standing permission for database edits. Distinguish saved env from effective container settings; owner controls recreation, retain exact images and avoid printing secrets. Plugin skill update, standalone skill import, image deployment and action refresh are separate. See operations.md and automation.md for incident and remaining safeguards.

## December 21, 2026: PRs 99–100 production capability checkpoint

PR 100 merge 4bb570bff63cdb087c77ab6fe1e5b8cac9b58f3e; build workflow 50937861662 succeeded and published sha256:835bc4fa30e77e9e4ac0acc7a0d7b4ab429a58a6ee2b2dce6a3fee2163117bd5. Owner deployed; live inventory verified exact running MCP and unchanged tunnel. PR 99 action refresh verified; PR 100 changed no signatures. Six fixed routine/snapshot backup preflight/run/status actions exposed and exercised. TRUENAS_ADMIN_ENABLED and exact TRUENAS_ROUTINE_BACKUP_PROFILES (semaphore,romm,authentik,mealie), TRUENAS_SNAPSHOT_BACKUP_PROFILES (nvme-appdata,personal) effective enablement verified via all six live preflights after owner added explicit Compose environment entries and recreated container. Saved private env alone did not reach container. Keep nonsecret flags narrowly scoped; no credential disclosure, new grants, generic RPC or self-redeployment. Distinguish enablement from per-run authorization. See automation.md for helper/retention reviews and confirmation fences; storage-backups.md for live results. No new scope or actions authorized by this documentation.

## December 21, 2026: rolling update and restore diagnostic deployment

PR 102 merge 909fb82b1fdeeaf90ed1e8178536a84a8fbcefcf published sha256:8cfb242bd476754ca77e25c88b4a2289c7ddd08834089e955c486047dc730d91. Owner deployed and refreshed, all four rolling execution actions exposed; disabled/no-plan live preflight verified. See automation.md. No actual application update or write pilot test. PR 103 added read-only observed hourly minima and recent 15-minute restore memory windows, gap/coverage flags and candidate counts. Its live smoke test failed NameError due to a local sample-count variable; prior CI omitted test_operations_diagnostics. PR 104 fixed the variable and included that suite in the mandatory image test job; 139 tests passed. PR 104 merge df31aa465e09eb5c1196a668e7efc33c6bc97564, push workflow 50947080874 succeeded, published ghcr.io/brentclothier/homelab-mcp@sha256:2058ee6a68be87c04710955023e0b6e88298b8d45fdf98f9e0703b001f036700. Owner redeployed, exact running image and unchanged running tunnel verified at 17:45 Pacific; existing truenas_restore_memory_readiness(24) returned complete structured windows. No signature changes, no refresh needed after PR 104. Container inventory and read-only RPC success not an end-to-end health/restore test. Require relevant suite actually executed and live smoke test for future releases; do not infer test coverage from workflow success alone. Keep the owner-controlled MCP deployment, private App binding, current scope and per-run authorization. No new privileges authorized. Owner does not want further routine memory/ARC tuning; retain actual verifier admission rule.

## December 21, 2026: RomM recovery preflight candidate
New fixed no-argument read-only truenas_romm_recovery_preflight aggregates bounded existing metadata reads. No new RPC or access scope, no volume contents or private configuration reads, no writes. The candidate must pass CI, be published, independently owner-deployed and exposed/refreshed before live verification. It intentionally leaves execution_ready false even when every metadata check passes: unresolved legacy copy scope/completion, /romm volume classification, private configuration recovery and full application restoration are explicit blockers. Separate owner-side reviewed evidence required. Do not expand rolling execution to RomM yet. See README-admin and storage-backups.

### December 21, 2026: SATA backup action candidate
Adds the fixed sata-appdata profile to existing snapshot preflight/run/status and new truenas_snapshot_backup_replicate(profile, confirmation, policy_reviewed). Only task 3 and replication 1; profile disabled unless explicitly added to existing backend opt-in list and existing separate admin gate enabled. No arbitrary RPC or new credential scope. After CI/image publication, owner redeploys only MCP without replacing active tunnel, refreshes actions, verifies exact raw read-only policy/baseline preflight and separate per-phase authorization before live write. Existing NVMe/Personal paths remain unchanged. No assumption that source changes or refresh alone prove exposed/deployed capability.

### December 21, 2026: HA backup destination metadata candidate

Adds one no-argument read-only truenas_ha_backup_evidence action using existing fixed filesystem.listdir/stat and exact dataset root verification on Backup/homeassistant. No new RPCs, permissions, caller paths, contents, VM control or key access; separate from HA backup-manager sensors. Existing action visibility and effective metadata read access must be verified after review, CI, exact image publication, owner redeploy and approved action refresh. Report unavailable or unsupported metadata as unknown, not absent backups. Compare date/size with HA manager and retain distinction from archive readability, decryption, independent emergency-key validation and isolated restore. SATA guarded snapshot/replication test passed on PR 111 image; effective profile name corrected and tracked job 20232 verified. See storage-backups and operations for evidence and recovery boundaries.

### December 21, 2026: PR 112 live HA evidence

PR 112 merged 435f81c195a6a16426cf9181af709787536836ed; push workflow 50975961204 test and build-and-push SUCCESS, published ghcr.io/brentclothier/homelab-mcp@sha256:6aefc76308f2cb318f7e2ae9c7a726de0c98b15bd53d1202e1ce7887bcea305c. Owner redeployed and refreshed; exact running image verified and original tunnel unchanged. New truenas_ha_backup_evidence exposed and live METADATA_VERIFIED at Dec 21 20:56 Pacific: seven automatic archives, seven distinct dates, latest filename 03:00, 19,640,320 bytes (18.73046875 MiB), mtime 03:00:07 Pacific, age 17.93 h, matches HA manager reported size and completion time. No new grants; metadata only, not contents, emergency-key or restore proof. Personal ZFS receive and checksum/native ACL comparisons were owner-run, not MCP operations; no general shell or destroy action. See storage-backups.md.

### December 22, 2026: Mealie migration and snapshot maintenance

Guarded SATA snapshot and separate replication actions used with explicit per-phase authorization, verified job 24331 and matching source/replica identities. Owner native snapshot manifest cleanup and ZFS send/receive performed outside MCP; no generic shell, deletion action, migration profile expansion or permissions changes. PR 114 is an owner-installed backup helper only, not a server image change; no MCP rebuild/action refresh. Existing Mealie creation profile is not a migration tool; do not reuse ABS fixed writes. New NVMe baseline must pass after scheduled replication, not by weakening preflight. Verify actual live runtime mounts, fresh archive and exact new replica identities separately. Preserve app binding and private telemetry.

December 23: RomM now uses NVMe database/resources/Redis and private env files, SATA legacy library/assets/config. PR 118 updates the MCP read-only preflight to the current split layout; historical owner diagnostic remains SATA-specific and pinned by the earlier smoke test. Neither authorizes writes. PR 116 changes only the owner-installed backup helper, not MCP image/action schemas. Routine profile remains enabled with per-run authorization; metadata-only preflight passed after cutover. No new MCP release or refresh needed for documentation/helper alone. Keep separate private plugin/standalone skill and app binding, no self-redeploy. Current next gate is scheduled NVMe replication and then MCP migration planning.

December 23 PR 118 merge 169dbe61fd1418d72fbdf207018cdb82e2a89a29; production run 51401995381 test and build-and-push SUCCESS, image sha256:9f7c5ea8c909ff8b950bb68a118b18ff13426d4d3d75272418ac51d147f76ea3 owner-deployed and verified live. TrueNAS recreated both MCP and tunnel containers, tunnel image unchanged and connector reads work. No signature change or refresh needed. Fixed RomM preflight verifies current NVMe appdata and replica task 3; 7/9 metadata checks pass, current replica false and replica env null as expected before first scheduled replication. Owner-only evidence remains separate; execution_ready false. Do not repurpose the old owner helper or run full restores. Control-plane storage move remains last after Authentik/Semaphore (live SATA mounts verified), owner independent console/UI only; no self-redeploy or second same-identity tunnel. See native MCP migration README.

### December 23, 2026 Pacific: two HomeLab access paths

Existing direct TestApp remains authoritative for KB, detailed reads, backup/recovery and separately authorized guarded writes. Separate HomeLab PCTX pilot exposes only list_functions, get_function_details and execute_typescript, with catalog limited to Diagnostics.pools(), Diagnostics.apps(), Diagnostics.alerts(). Verify actual current catalog and tool availability, use sequential bounded batches, compact coverage-aware output and explicit null/error/truncation handling. A successful script does not prove all queries succeeded. No writes through PCTX, no fallback through ITS/Humboldt connectors or bypass of denied direct actions. Direct read fallback when PCTX unavailable, label which source used.

Owner reported all three outer tools and all three live diagnostic calls successful from a separate conversation. Tunnel client v0.0.14 supports static runtime/discovery header injection, verified MCP initialization and control-plane metadata in logs. OAuth discovery warning observed but not established as cause of prior empty tool list. Individual connection resolved discovery per owner; distinguish installed catalog entry, individual connection and tools active in current chat. Do not weaken authentication or substitute demo server.

Private combined HomeLab plugin created from Test App with both existing app bindings independently verified. Bundled skill and direct reads passed in selected-plugin tests; initial PCTX exposure failed despite correct manifest and three enabled tools. Static tool discovery (dynamic disabled) preceded owner-reported success in ordinary Chat at 18:50:51 Pacific December 23: all three outer tools, one sequential PCTX execution, three diagnostics, zero TestApp calls or writes. Delayed catalog propagation is plausible but unproven; exclusive provider attribution and persistent availability remain unverified. HomeLab is primary; original packages, app registrations and separate tunnel identities are retained as recovery paths. HomeLab v0.1.28 independently verified, both bindings unchanged, private owner-only sharing. Standalone skill package supplied separately; import is not established. Original PCTX workspace default disabled, testing-role install only (owner reports sole membership), site visitors disabled; catalog listing and effective audience are separate checks. Do not broaden campus access. If tools are absent, check current tool catalog, individual connection, exact app policy and product surface, and use approved direct fallback if permitted. No server rebuild, credential change, or automatic permission change to troubleshoot exposure. Existing daily Health Watch saved instructions updated December 23 and independently re-read: PCTX-first summary batch when the correct connector is exposed, direct reads for all deeper checks and permitted fallback, existing backup/restore thresholds and grace periods unchanged. Daily 20:20 Pacific schedule and enabled state unchanged; no duplicate automation. Actual scheduled-run PCTX access and execution remain unverified. Do not equate quiet delivery with successful PCTX coverage. Primary HomeLab v0.1.29 verified private owner-only with both bindings preserved; bundled checkpoint records later independent Chat execution, owner post-tunnel isolation tests and the next replication gates. Standalone validated package requires separate owner import.

### December 24, 2026 Pacific
Direct administrative MCP rebuilt for PR 131, merge 8e2a5ea7189e237520764ceeac7d92ba94472373, main push run 51718308650 published exact digest sha256:0bc8654a288a674f6e52b0b6fde74f3d85259122a4417e8affea27917cf7c140. Owner updated image only, live container inventory confirms MCP and unchanged tunnel running; existing rolling execution preflight responds disabled and blocked. No action schema change or permission expansion required for this code update. Separate read-only PCTX configuration replica present after Dec 24 scheduled baseline; individual private metadata/identity review remains distinct. Preserve both original app bindings, private owner-only combined HomeLab package and distinct tunnel identities. No self-redeployment; original MCP storage still SATA and last migration. Existing package update and standalone skill import are separate from backend deployment. Do not publish private network addresses, raw configuration, tokens or recovery-bundle identifiers. When a private TrueNAS HTTPS root redirects to HTTP, direct HTTPS /ui/ worked; no change to TLS or exposure.

### December 27 evening checkpoint
PR 131 image and original tunnel unchanged across owner-only NVMe storage migration; both running exact pinned references, representative direct reads passed, saved config and cached runtime image IDs post-start not independently rechecked. No rebuild/action refresh required for path-only move. Independent PCTX apps/pools/alerts calls passed while direct admin app stopped and after cutover; retain distinct security boundaries and both private app bindings. Pilot native migration is planned, not completed. For HA use bounded backup status and independent NAS metadata; raw Supervisor/Host details supplied by owner because classified logs omit messages. Directory ACL tool correctly denied HA dataset outside enabled scope; do not expand permissions to troubleshoot. Owner UI ACL evidence and CIFS error -113 distinguished transport from authorization; original private Tailscale SMB route with existing dedicated credentials restored, manual backup completion and NAS timestamp/size matched. UniFi current Network Settings search syslog leads to CyberSecure > Traffic Logging > Activity Logging (Syslog); Internally Stored stops SIEM forwarding. Owner restored private SIEM destination and UDP 5514; collector new event timestamp/count verified. Do not infer packet loss or server regression from quiet listener alone. Verify overnight scheduled gates; no new backend capability, public exposure or standing write authority.

### December 28 — two native apps verified
PR 134 merged 6ce84f6bb2c0f22c6f2cb7af33bda94341f66bc1, live KB retrieval passed. Combined HomeLab v0.1.31 previously published with both bindings and private owner-only audience preserved; standalone import not established. PCTX now separate native homelab-pctx custom app, original administrative homelab-mcp unchanged. Owner stopped old tunnel before native installation, same existing connector identity retained. Direct native container inventory and PCTX list_functions plus one sequential execute_typescript batch passed at 08:32:09 Pacific; three approved functions only, ten running native apps and three ONLINE pools, no warning/critical alerts. Owner compared full runtime environment values and actual image IDs privately, network memberships and targeted connectivity restrictions passed. No action refresh, rebind, new grant or image rebuild required. Do not expose private config or logs. New configuration replica pending Dec 29. Preserve private audience and separate credentials, direct recovery path and stopped original containers. Next bounded read-only tool expansion via reviewed backend/CI, measured production comparison; no new permission or write authority by this checkpoint.

### December 29 Pacific — current direct and PCTX access

PR 136 introduced fixed PCTX health_summary; PR 139 added backup_audit. Current PCTX image ghcr.io/brentclothier/homelab-pctx@sha256:b1df2e7842ada5571c74213a10d502021429359560678322d22086f164346226 and diagnostics ghcr.io/brentclothier/homelab-diagnostics@sha256:0df0507094a537eef8d0521a7bd460370f276c3def6fea3aa50bb036035e7fd8 published by exact main push 52695034746 and applied via first reviewed guarded deployment job 49968 SUCCESS, receipt COMPLETE. Existing distinct tunnel unchanged. Seven inner functions: pools, apps, alerts, snapshotTasks, replicationTasks, healthSummary, backupAudit. Five outer actions include existing list_functions/get_function_details/execute_typescript and fixed health_summary/backup_audit; refreshed and live tested. Prefer fixed no-argument actions when sufficient, dynamic Code Mode only for bounded justified combinations; direct TestApp for KB, detailed reads, authorized guarded changes. Fixed outer health summary measured about 1.1s versus dynamic 2.4s in individual samples, not controlled benchmark or measured token savings. Backup audit at 22:44 Pacific and 23:00 returned three fresh matching root pairs. No extra RPC or credentials in PCTX; dedicated read-only backend role remains broader than exposed projections. Never route through ITS/Humboldt.

Direct admin PR 140 image ghcr.io/brentclothier/homelab-mcp@sha256:65cc11af033dcd21119a190d9a36604c8b3b165305f63cfe81bcecd3cb256bba (main push 52698497805, build 184) owner-deployed, actual running reference verified and refreshed. Guarded PCTX release actions preflight, plan, apply, status, finish, rollback_plan, rollback and read-only isolation exposed; finish host evidence option rechecks fresh private marker. Explicit per-release owner approval and reviews remain mandatory. No arbitrary RPC, new grants, generic shell or self-redeploy. PRs 141/142 are host helper only, no new image or action refresh. Manual and scheduled marker read PASS; reader coverage text remains conservative fixed IPv4 probes and metadata, not independent details of IPv6 statuses. See automation for precise scope and non-exposure limitations. Existing private combined plugin and standalone skill are independent updates; preserve both app bindings and owner-only audience. Health Watch saved PCTX-first, actual scheduled PCTX usage not yet established; prefer fixed summary/audit when updating existing watch, not a duplicate. No proof of rollback or exhaustive isolation.

### December 30 Pacific — four fixed workflows, current deployed pins

PR 144 added app_update_audit / appUpdateAudit; PR 145 added storage_audit / storageAudit. Current exact deployed diagnostics image ghcr.io/brentclothier/homelab-diagnostics@sha256:33a39c4e889f94a8a42e97f54e5aa52fbdefed67a559afb9821c952402895256 and PCTX image ghcr.io/brentclothier/homelab-pctx@sha256:b9f24fc4f85689c04ced7d00e0051e3604a3b054d1c81ee682c007a0f9dcc756, commit 34e3069c63467a8cdb19bcb1a7a5f6e8506330df, main release workflow 52804627518, TrueNAS job 51811 SUCCESS, receipt COMPLETE. Predecessor PR 144 pins retained: diagnostics sha256:4efc3d1f754d75a3eb8dc27e28e48aef4a86355bc7ead590d55ca5692f3f923e and PCTX sha256:8c029338ba8c606ca8b1eb22dc01a69eaf859d40c6a74ce947dbb9b31685f38f. Both owner-approved deployments and action refreshes verified. Nine inner functions (pools, apps, alerts, snapshotTasks, replicationTasks, healthSummary, backupAudit, appUpdateAudit, storageAudit); seven outer actions (list_functions, get_function_details, execute_typescript, health_summary, backup_audit, app_update_audit, storage_audit). Prefer fixed no-argument actions for routine checks, avoid redundant equivalent calls; dynamic sequential only when useful. No new backend RPC, credentials, mounts or network routes. Administrative MCP unchanged. No exposed ChatGPT Admin/Creator/Management tool refresh action identified; owner refreshes existing PCTX tools, not rebind or expand audience. Verify live exposure after each release.

App audit separates app and catalog versions, unknown/conflict, custom and database review; same reported app version does not prove harmless catalog change. Storage audit bounded pool.query, allocation/size not usable dataset space, topology counts and counter coverage, scan function/state/errors/timestamps; missing evidence is unknown. Use direct TestApp for temperatures, schedules, archive/restore, retention and detailed evidence; no new standing write authority. Health Watch verified saved four fixed actions plus current private isolation reference; scheduled commissioning not yet observed. No actual model token/billing comparison available. Tool latency/output comparisons must use actual measured samples and comparable scope, not presume PCTX faster. Preserve private plugin bindings and audience; standalone skill and bundled snapshot separate.


### December 31 Pacific — administrative MCP current release and independent deployment

PR 147 (merge 4e612ad078e121f381b5ca9a93b7058e7bb74420, main push 52810584970) adds bounded truenas_recovery_readiness_audit; owner deployed and live-tested. PR 158 (merge 0a432a0bfd427e334886d4023b7a35433a8c5e6a, main push 52926384254) changes image metadata; current exact running administrative image ghcr.io/brentclothier/homelab-mcp@sha256:216453942754bcb62bc9e26c26be13f21103228b75a8399cfcd61014780b02f3. Retained prior PR 147 image ghcr.io/brentclothier/homelab-mcp@sha256:98e496ee902be7cd8e2ca8505ab94bb23050ddaf9e5d1c2841b2814c8a881227. Rebuild layers differ; limited owner comparison of Python version, app source hashes, package inventory and image defaults found no difference, not exhaustive reproducibility proof. All three native jobs 54218/54255/54290 owner-confirmed COMPLETE. Both connectors live after each; PCTX exact pins unchanged from PR 145. No new PCTX grants, routes, refresh or binding changes. Prefer fixed four PCTX audits and bounded direct actions for deeper evidence.

Independent Semaphore template 8 with fixed credential gate and owner-local approvals is commissioned; launch through independent native UI rather than active administrative connector. Previous commissioning tasks were initiated via existing MCP Semaphore action, execution independent but initiation was not. Remote protocol only probe/apply exact private approved plan; no approval/status/finish or general remote execution. PR 159 owner-local utility installed and idempotent finish tested, prepare not yet live exercised. No image/action changes for host helper. Never publish credentials, addresses, private plan IDs or bundle identifiers. See automation and host-execution README; no new standing authorization.

### December 31 Pacific — diagnostic release lifecycle verified and next scope

PCTX PR 145 (same pins documented above) rollback to PR 144 job 57301 and reapplication job 57474 both COMPLETE; administrative PR 158 containers unchanged. All nine inner functions and four fixed audit actions rediscovered and tested after reapply; marker fresh PASS. Both MCP environments commissioned; no rebuild/action refresh required for these tests. Health Watch saved private reference independently verified current for job 57474; old reference absent, cadence unchanged and enabled. Actual scheduled coverage under revised instructions not yet verified. No new permissions or binding changes. Semaphore read-only runtime evidence confirmed no upgrade candidate, rolling execution disabled. HA VM management next: discover existing bounded reads and exact native VM contract, keep control-plane and guest-level APIs distinct; propose only narrowly scoped lifecycle operations for authoritative HAOS VM after recovery review, explicit approval, tracked jobs and independent service verification. No generic RPC, force stop, duplicate controller or autonomous changes. Smart-home configuration/control remains separate future track.


### December 31 Pacific — HA diagnostics and lifecycle exposure

PR 163 image sha256:7faabd8bd63d57a7f9560daa8798f09b14e6054c234c087061dcd201233f755c deployed job 57789 COMPLETE, owner refreshed and all three read-only HA actions tested. PR 165 merge d3f0ff81edd829970ed97d47add218efdb9a4b71, main push 53097468382, current exact administrative running image ghcr.io/brentclothier/homelab-mcp@sha256:8dfdeaf18c2af148f594f2d0e9a4a9f21d10556c1a57a1f086f392f533d9d2c3, native job 57856 owner-confirmed COMPLETE; both connectors and unaffected services checked independently. Previous PR 163 image retained as recovery pin. Refreshed action inventory exposes fixed HA lifecycle preflight/execute/status; stop/start preflight disabled and IMMUTABLE_BINDING_UNAVAILABLE, no confirmation. No VM writes, restore attestation, or private identity binding yet. Do not invoke execute while commissioning incomplete; live API property diagnosis first. PR 164 root-local helper installed; subsequent owner-release did not require reinstall, Semaphore changes or plan transfers. Candidate single-paste owner-release-review still requires external independent check and owner confirmation; automatic external verification/attestation transport not supported by the current approved capabilities. Do not change credential scope, plugin binding/audience or PCTX read-only boundary to remove manual review. See automation.

### December 31 Pacific — HA binding verified, execution still disabled

PR 168 exact running image ghcr.io/brentclothier/homelab-mcp@sha256:10bb39e4f9d202b800e2cb13e4a3fd26705a54154b1384043192cf6b313fca8f supersedes PR 165/167. Job 58004 COMPLETE; action names unchanged. Both connectors verified. Fixed HA VM binding now verified, private pin and isolated recovery attestation not configured, lifecycle execution disabled. Isolated VM-level boot, Core running, config validation and graceful shutdown passed owner-local rehearsal with independent native status and production HA verification; separate encrypted guest backup recovery and physical integrations remain untested. Do not equate owner console output with authenticated recovery guest endpoint, or change credentials, action scope or plugin audience. Pending private evidence, recovery gate review and controlled commissioning; no production stop/start submitted.
