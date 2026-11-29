# Native TrueNAS RomM migration candidate

Not an approved deployment. Keep MariaDB and RomM on the exact source image manifests, avoid an engine conversion and version upgrade during migration. Use local host paths, no database port publication. Preserve original library/assets/config mount destinations.

Before a guarded create action is implemented and enabled:
- Confirm the old app and database remain stopped; inspect the image-declared anonymous /romm volume for any additional persistent data. Do not overlay the entire application directory with a stale copy.
- Verify repaired database, independent physical archive, tested logical dump, and matching rollback snapshots for all restored datasets. Preserve original database accounts and auth secret; validate app credentials against repaired data.
- Resolve host paths, private interface, available port, and original environment from private owner-controlled settings. No secrets in Git or MCP arguments. Validate quoting and Compose interpolation (including literal dollar signs); prevent arbitrary YAML, paths, revision or arguments in exposed tools.
- Add a fixed immutable commit/blob verification, backend opt-in, bounded destination preflight, persistent attempt fence and tests. Never retry an ambiguous create; inspect job and runtime state. Do not self-redeploy the MCP tunnel.
- Verify actual runtime mounts, exact image manifests, login, game count, saves, assets, and representative playback/download; protect local appdata through recursive snapshots and independent replication. Add consistent scheduled database dumps with restore tests. Retain the stopped source and independent recovery copies.
