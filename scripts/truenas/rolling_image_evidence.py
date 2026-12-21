#!/usr/bin/env python3
"""Owner-run fixed read-only Docker inspection; publish private identity markers.

Requires root on the NAS. No Docker socket or command execution is exposed to
MCP. Never starts a container, pulls an image or reads container environments.
"""
import argparse
import os
import re
import stat
import subprocess
import time
from pathlib import Path

ROOT = Path("/mnt/Backup/system")
EVIDENCE = ROOT / "rolling-image-evidence"
DOCKER = "/usr/bin/docker"
PROFILES = {
    "semaphore": {"semaphore": "semaphoreui/semaphore", "postgres": "postgres"},
    "romm": {"romm": "rommapp/romm", "romm-db": "mariadb"},
}
HEX = r"[0-9a-f]{64}"
MARKER = re.compile(r"[a-z0-9-]+--" + HEX + r"--" + HEX + r"--" + HEX + r"--[0-9]{10}\.marker")


def docker(*args):
    result = subprocess.run([DOCKER, *args], check=True, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=20, env={"PATH": "/usr/bin:/bin", "HOME": "/root"})
    if len(result.stdout) > 65536:
        raise ValueError("Unexpected Docker output size.")
    return result.stdout.strip()


def canonical(ref):
    return ref.removeprefix("docker.io/").removeprefix("index.docker.io/").removeprefix("library/")


def verify_directory(path, private=False):
    s = path.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022
            or path.resolve(strict=True) != path
            or (private and s.st_mode & 0o077)):
        raise ValueError("Unsafe evidence directory.")
    return s


def collect(profile):
    services = PROFILES[profile]
    ids = docker("ps", "-q", "--no-trunc", "--filter",
                 "label=com.docker.compose.project=ix-" + profile).splitlines()
    if len(ids) != len(services) or any(not re.fullmatch(HEX, i) for i in ids):
        raise ValueError("Expected exact running Compose services.")
    seen = {}
    stamp = int(time.time())
    for cid in ids:
        fields = docker("inspect", "--format",
            '{{.Id}} {{index .Config.Labels "com.docker.compose.project"}} '
            '{{index .Config.Labels "com.docker.compose.service"}} '
            '{{.State.Running}} {{.Image}} {{.Config.Image}}', cid).split()
        if len(fields) != 6:
            raise ValueError("Unexpected runtime image inspection.")
        ident, project, service, running, image, configured = fields
        if (ident != cid or project != "ix-" + profile or service not in services
                or service in seen or running != "true" or not re.fullmatch("sha256:" + HEX, image)):
            raise ValueError("Unexpected container identity.")
        data = docker("image", "inspect", "--format",
                      '{{.Id}} {{.Os}} {{.Architecture}} {{range .RepoDigests}}{{.}} {{end}}',
                      image).split()
        if len(data) < 4 or data[:3] != [image, "linux", "amd64"]:
            raise ValueError("Unexpected image platform or identity.")
        prefix = services[service] + "@sha256:"
        digests = {canonical(ref)[len(prefix):] for ref in data[3:]
                   if canonical(ref).startswith(prefix)
                   and re.fullmatch(HEX, canonical(ref)[len(prefix):])}
        tag = canonical(configured)
        base = services[service] + ":" + {
            "semaphore": "latest", "postgres": "16-trixie",
            "romm": "latest", "romm-db": "13.0",
        }[service]
        if tag == base:
            if len(digests) != 1:
                raise ValueError("Expected unique retained repository digest.")
            digest = next(iter(digests))
        elif tag.startswith(base + "@sha256:") and re.fullmatch(HEX, tag[len(base + "@sha256:"):]):
            digest = tag[len(base + "@sha256:"):]
            if digest not in digests:
                raise ValueError("Configured digest not retained on actual running image.")
        else:
            raise ValueError("Unexpected configured image reference.")
        seen[service] = f"{service}--{cid}--{image[7:]}--{digest}--{stamp}.marker"
    if set(seen) != set(services):
        raise ValueError("Runtime service set changed.")
    return list(seen.values())


def publish(profile, markers):
    # Existing independent dataset must be mounted. Never write to underlying boot storage.
    root = verify_directory(ROOT)
    if subprocess.run(["/usr/bin/mountpoint", "-q", str(ROOT)], check=False,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        raise ValueError("Backup/system is not a mountpoint.")
    for path in (EVIDENCE, EVIDENCE / profile):
        path.mkdir(mode=0o700, exist_ok=True)
        if verify_directory(path, private=True).st_dev != root.st_dev:
            raise ValueError("Evidence crosses a mount.")
    directory = EVIDENCE / profile
    old = list(directory.iterdir())
    if len(old) > 8 or any(not MARKER.fullmatch(p.name) or not p.is_file()
                           or p.is_symlink() or p.lstat().st_uid != 0
                           or p.lstat().st_nlink != 1 for p in old):
        raise ValueError("Unexpected evidence directory content.")
    for name in markers:
        path = directory / name
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o600), "wb") as stream:
            stream.write(b"owner-runtime-image-identity-v1\n")
            stream.flush()
            os.fsync(stream.fileno())
    # A partially published or duplicate set fails closed in MCP.
    for path in old:
        path.unlink()
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=sorted(PROFILES))
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Run as the NAS owner with sudo.")
    os.umask(0o077)
    markers = collect(args.profile)
    publish(args.profile, markers)
    print(f"Published {len(markers)} private runtime identity markers for {args.profile}.")


if __name__ == "__main__":
    main()
