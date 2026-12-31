# Independent deployment adapter candidate

The offline deployment contract PR 149 merged and its main-push validation
passed. This increment adds native app.update payload construction and a
filesystem receipt store, with no executable host entrypoint or RPC transport.

The payload is a deep copy of the saved two-service custom configuration;
only homelab-mcp's exact image pin changes. The existing guarded PCTX release
uses app.update with custom_compose_config, but the administrative app's
installed schema and complete effective configuration must still be verified
read-only before sending any request. No production mutation is authorized.

Receipts require an owner-private directory and exclusive nonblocking file
lock. Initial PENDING creation is exclusive, file and directory are fsynced,
and subsequent state changes use same-directory atomic replacement. Existing
incomplete receipts, corrupt files, unexpected entries and interrupted
temporary files block subsequent plans. Complete receipts prevent exact-plan
replay; rollback references a complete exact reverse receipt. Preserve all
receipts, never delete an unresolved fence to retry. Filesystem tests use
temporary synthetic directories under the CI runner's UID.

The future trusted root-only entrypoint must enforce root ownership and
non-writable ancestors, filesystem ACL and persistent mount identity, strict
approval record access, exact baseline and fresh independent evidence, and
hold the same lock over the final recheck, pending write and submission.
It must independently validate job identity, time, arguments and result,
and bind actual functional review to the receipt before advancing state.
A bare boolean or transition request from a remote client is not evidence.
No exposed caller-selected directory, payload, event, job ID or command.
No lock protection against external native UI maintenance; no concurrent
maintenance. A crash after submission but before job recording leaves PENDING
and requires owner reconciliation, not another submission.

No host install, write account, new permission, image rebuild, tool refresh,
live deployment, or rollback in this increment. Preserve the verified
read-only Semaphore template and its credentials unchanged.
