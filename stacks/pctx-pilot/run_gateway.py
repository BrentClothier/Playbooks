"""Supervise private PCTX and its authenticated ingress; no shell."""
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time

def main():
    ingress = os.environ["PCTX_INGRESS_TOKEN"]
    upstream = os.environ["DIAGNOSTICS_BEARER_TOKEN"]
    if ingress == upstream or any(not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", v)
                                  for v in (ingress, upstream)):
        raise ValueError("Two distinct private bearer tokens required")
    Path(os.environ["HOME"]).mkdir(mode=0o700, exist_ok=True)
    children = []
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        # Only the necessary upstream bearer reaches PCTX itself.
        common = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE") if k in os.environ}
        pctx = subprocess.Popen(["/usr/local/bin/pctx", "--config", "/pilot/pctx-production.json",
                                 "code-mode", "start", "--host", "127.0.0.1",
                                 "--port", "18080", "--no-banner"],
                                env={**common, "DIAGNOSTICS_BEARER_TOKEN": upstream})
        children.append(pctx)
        deadline = time.monotonic() + 45
        while not stopping:
            if pctx.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("PCTX startup failed")
            try:
                with socket.create_connection(("127.0.0.1", 18080), timeout=1):
                    break
            except OSError:
                time.sleep(0.25)
        if stopping:
            return 0
        gateway = subprocess.Popen([sys.executable, "/pilot/gateway.py"],
                                   env={**common, "PCTX_INGRESS_TOKEN": ingress})
        children.append(gateway)
        while not stopping:
            if any(child.poll() is not None for child in children):
                return 1
            time.sleep(0.25)
        return 0
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

if __name__ == "__main__":
    sys.exit(main())
