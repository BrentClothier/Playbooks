"""Fixed read-only status task entrypoint."""
from semaphore_readiness import status_main

if __name__ == "__main__":
    raise SystemExit(status_main())
