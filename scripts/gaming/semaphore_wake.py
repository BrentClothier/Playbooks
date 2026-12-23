"""Fixed wake entrypoint with owner-enabled readiness verification."""
from semaphore_readiness import wake_main

if __name__ == "__main__":
    raise SystemExit(wake_main())
