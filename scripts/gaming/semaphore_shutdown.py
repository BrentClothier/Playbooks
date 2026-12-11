"""Fixed shutdown entry point for the reviewed Semaphore task."""
from semaphore_power import main

if __name__ == "__main__":
    raise SystemExit(main("shutdown"))
