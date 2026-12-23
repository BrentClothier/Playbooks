#!/usr/bin/env python3
"""Owner-run preparation only: no dataset creation, image pull or app deploy.

Render the reviewed Compose template privately with three generated passwords.
Requires fresh owner-created datasets. Existing output is never overwritten.
"""
import argparse
import json
import os
from pathlib import Path
import re
import pwd
import tempfile
import secrets
import stat
import subprocess

BASE = Path("/mnt/NVMe/appdata/humboldt")
DB = BASE / "database"
CONFIG = BASE / "config"
OUT = CONFIG / "deployment-v1"
TEMPLATE = Path(__file__).resolve().parents[2] / "stacks/humboldt-data/docker-compose.truenas.yml"


def require(condition):
    if not condition:
        raise ValueError("preflight failed")


def image_ref(value, component):
    require(re.fullmatch(
        rf"ghcr\.io/brentclothier/humboldt-native-{component}@sha256:[0-9a-f]{{64}}", value
    ))
    return value


def protected_dir(path):
    require(path.resolve(strict=True) == path)
    for parent in (path, *path.parents):
        s = parent.stat()
        require(s.st_uid == 0 and stat.S_ISDIR(s.st_mode) and not s.st_mode & 0o022)


def variables(db_image, app_image):
    values = {name: secrets.token_hex(32) for name in
              ("HUMBOLDT_ADMIN_PASSWORD", "HUMBOLDT_INGEST_PASSWORD", "HUMBOLDT_READER_PASSWORD")}
    require(len(set(values.values())) == 3)
    values.update(HUMBOLDT_DB_IMAGE=image_ref(db_image, "db"),
                  HUMBOLDT_APP_IMAGE=image_ref(app_image, "app"),
                  HUMBOLDT_DB_PATH=str(DB), HUMBOLDT_API_PORT="8780")
    return values


def render(v):
    # Compose may reject a character device as an env-file. Use an empty
    # regular private file and the actual account's home for CLI discovery.
    # The owner invocation requires root; CI deliberately uses its own UID.
    with tempfile.TemporaryDirectory(prefix="humboldt-compose-") as tmp:
        empty = Path(tmp) / "empty.env"
        empty.touch(mode=0o600)
        p = subprocess.run(
            ["/usr/bin/docker", "compose", "--project-name", "ix-humboldt",
             "--project-directory", str(TEMPLATE.parent), "--env-file", str(empty),
             "-f", str(TEMPLATE), "config", "--format", "json"],
            env={"PATH": "/usr/bin:/bin", "HOME": pwd.getpwuid(os.geteuid()).pw_dir,
                 "LC_ALL": "C", **v},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=30,
        )
    require(len(p.stdout) <= 65536)
    model = json.loads(p.stdout)
    require(set(model["services"]) == {"db", "api"} and set(model["networks"]) == {"backend"})
    db, api = model["services"]["db"], model["services"]["api"]
    require(db["image"] == v["HUMBOLDT_DB_IMAGE"] and api["image"] == v["HUMBOLDT_APP_IMAGE"])
    require(not db.get("ports") and "build" not in db and "build" not in api)
    require(len(api["ports"]) == 1)
    port = api["ports"][0]
    require(port.get("host_ip") == "127.0.0.1" and str(port["published"]) == "8780"
            and int(port["target"]) == 8780 and port.get("protocol", "tcp") == "tcp")
    require(len(db["volumes"]) == 1 and not api.get("volumes"))
    mount = db["volumes"][0]
    require(mount["type"] == "bind" and mount["source"] == str(DB)
            and mount["target"] == "/var/lib/postgresql/data"
            and mount["bind"]["create_host_path"] is False)
    require(db["environment"]["POSTGRES_PASSWORD"] == v["HUMBOLDT_ADMIN_PASSWORD"]
            and db["environment"]["HUMBOLDT_INGEST_PASSWORD"] == v["HUMBOLDT_INGEST_PASSWORD"]
            and db["environment"]["HUMBOLDT_READER_PASSWORD"] == v["HUMBOLDT_READER_PASSWORD"])
    require(api["environment"] == {
        "RESEARCH_DB_PASSWORD": v["HUMBOLDT_READER_PASSWORD"]})
    require(api["entrypoint"] == ["python", "-m", "uvicorn", "humboldt_etl.research_api:app",
                                 "--host", "0.0.0.0", "--port", "8780"])
    for service in (db, api):
        require(not service.get("privileged") and set(service["networks"]) == {"backend"})
    # Let the TrueNAS application manager supply the Compose project name.
    model.pop("name", None)
    model["networks"]["backend"].pop("name", None)
    return model


def write_private(path, model):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(model, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def main():
    parser = argparse.ArgumentParser(description="Prepare fresh Humboldt application configuration privately")
    parser.add_argument("--db-image", required=True)
    parser.add_argument("--app-image", required=True)
    args = parser.parse_args()
    try:
        require(os.geteuid() == 0)
        protected_dir(DB)
        protected_dir(CONFIG)
        require(os.path.ismount(DB) and os.path.ismount(CONFIG))
        require(not any(DB.iterdir()) and not OUT.exists() and not OUT.is_symlink())
        v = variables(args.db_image, args.app_image)
        compose = render(v)
        OUT.mkdir(mode=0o700, exist_ok=False)
        # JSON is valid YAML; do not copy either of these private files to Git.
        write_private(OUT / "compose.json", compose)
        write_private(OUT / "legistar-policy.json", {
            "db_image": v["HUMBOLDT_DB_IMAGE"], "app_image": v["HUMBOLDT_APP_IMAGE"],
            "ingest_password": v["HUMBOLDT_INGEST_PASSWORD"]})
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Preparation blocked or incomplete. Inspect the private output directory locally; do not retry blindly.")
        return 1
    print("Prepared private files in " + str(OUT) + "; no application deployed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
