"""Fixed shutdown entry point for the reviewed Semaphore task."""
from semaphore_readiness import shutdown_main

if __name__ == "__main__":
    raise SystemExit(shutdown_main())
