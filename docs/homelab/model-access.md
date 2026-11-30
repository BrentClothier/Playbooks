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
