# Administrative MCP deployment controller: offline policy candidate

December 30, 2026 Pacific: owner provisioned the dedicated read-only preflight
account, exact sudo grant, unique restricted key, and private Semaphore variable
group. Local preflight passed; unrelated sudo and helper writes denied. Owner
verified forced command replaces an alternate command, forwarding and PTY denied.
Semaphore project 1 template 7 task 43 SUCCESS at 22:05:55 Pacific, exact PR 148
merge 93b92e4094c7003a21d285ab58e2417e78eba9e9, all seven checks true.
No deployment authorized or rollback tested. Password policy, other access
routes, service reload persistence and outage operation remain unverified.
Retain the read-only account unchanged; never reuse its credential for writes.

This increment is an offline policy library and synthetic tests only. It
validates canonical exact-image plans, a fifteen-minute maximum approval
window, observed baseline fingerprint, explicit evidence inventory, and exact
reverse of a completed prior receipt for rollback. Its transition rules stop
at REVIEW_REQUIRED on uncertain outcomes. It does NOT authenticate approval,
verify evidence, persist receipts, run host commands, or grant authority.
No production install or action refresh.

Before implementing a write adapter:

* Verify native app.update custom Compose schema on installed TrueNAS, using
  read-only inspection. Preserve every saved field and private environment
  input; only the administrative MCP image pin may change. Tunnel identity,
  configuration, mounts and PCTX remain unchanged. Never start a second tunnel.
* Bind canonical saved configuration, private file identities/content hashes,
  runtime IDs and cached prior/target image identities into a private baseline.
  Verify reviewed main-push CI and registry digest, not a mutable tag. Candidate
  staging/pull, if necessary, is a separately reviewed step.
* Root-owned approval record on the independent host, bound to exact plan,
  expiry and operation. Do not accept remote caller booleans as authorization.
  A separate write credential, if ever approved, must only request a fixed
  operation using an already approved local plan; no caller paths, commands,
  credentials, arbitrary RPC, Docker socket or generic sudo.
* Root-private durable single-use receipt and lock; fsync pending state before
  submission, exact job identity and bounded status reads. Crash/timeout,
  unknown job or configuration drift requires manual reconciliation, never
  automatic replay or receipt deletion. No concurrent native UI maintenance;
  local locking is not atomic CAS against external writers.
* Verify full saved config and runtime after job completion, then independently
  test the actual connector from ChatGPT, and PCTX/other unaffected services.
  Keep Semaphore UI and native console as recovery paths. No auto rollback.
  Exact prior image rollback needs separate fresh approval, recovery evidence,
  and a reviewed completed receipt. Failed initial deployment may need native
  owner recovery rather than automated rollback.
* Exercise synthetic failure cases, review host adapter and CI, then validate
  read-only observations on the actual host before any owner-authorized write.
  Same physical host is not host-failure redundancy.

No secrets, actual private plan IDs or network identifiers in Git.
