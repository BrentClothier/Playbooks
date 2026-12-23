#!/usr/bin/env bash
# Disposable GitHub-hosted CI only. Never run against a production project.
set -euo pipefail
test "$GITHUB_ACTIONS" = true
cd "$(dirname "$0")/.."

python3 -B -m unittest discover -s ../../scripts/humboldt -p 'test_native.py' -v
# Validate the actual Compose renderer without pulling or starting images.
PYTHONPATH=../../scripts/humboldt python3 -B - <<'PY'
import prepare_native as p
v = p.variables("ghcr.io/brentclothier/humboldt-native-db@sha256:" + "a"*64,
                "ghcr.io/brentclothier/humboldt-native-app@sha256:" + "b"*64)
p.render(v)
print("Private Compose rendering validated")
PY

docker pull postgis/postgis:17-3.7
docker pull python:3.13-slim
db_base="$(docker image inspect --format '{{index .RepoDigests 0}}' postgis/postgis:17-3.7)"
app_base="$(docker image inspect --format '{{index .RepoDigests 0}}' python:3.13-slim)"
printf 'Build inputs: %s\n%s\n' "$db_base" "$app_base"
docker build --build-arg "POSTGIS_BASE=$db_base" -f db/Dockerfile.truenas -t humboldt-native-db:ci .
docker build --build-arg "PYTHON_BASE=$app_base" -t humboldt-native-app:ci etl

docker run --rm --network none --read-only \
  --mount "type=bind,source=$PWD/ci/test_native_job.py,target=/app/test_native_job.py,readonly" \
  --entrypoint python humboldt-native-app:ci -B -m unittest -v test_native_job

scratch="$(mktemp -d)"
export HUMBOLDT_DB_PATH="$scratch/pgdata"
mkdir "$HUMBOLDT_DB_PATH"
export HUMBOLDT_DB_IMAGE=humboldt-native-db:ci
export HUMBOLDT_APP_IMAGE=humboldt-native-app:ci
export HUMBOLDT_ADMIN_PASSWORD="$(openssl rand -hex 24)"
export HUMBOLDT_INGEST_PASSWORD="$(openssl rand -hex 24)"
# Exercise conninfo escaping as well as SQL literal quoting.
export HUMBOLDT_READER_PASSWORD="ci reader ' $(openssl rand -hex 24)"
export HUMBOLDT_API_PORT=18780
unset HUMBOLDT_S3_ENDPOINT HUMBOLDT_S3_ACCESS_KEY HUMBOLDT_S3_SECRET_KEY

compose=(docker compose -p humboldt-native-ci -f docker-compose.truenas.yml -f docker-compose.truenas.jobs.yml --profile tools)
cleanup() {
  local rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "Native smoke test failed (CI-only fixture environment)." >&2
    "${compose[@]}" ps || true
  fi
  "${compose[@]}" down --volumes --remove-orphans || true
  # Only the private scratch directory created above on this disposable runner.
  sudo rm -rf -- "$scratch"
}
trap cleanup EXIT

"${compose[@]}" config --quiet
"${compose[@]}" up -d --wait --wait-timeout 240 db api
"${compose[@]}" run --rm --no-deps etl db-health

# Validate extension versions, role restrictions and real login privileges.
"${compose[@]}" exec -T db bash -ec '
export PGPASSWORD="$POSTGRES_PASSWORD"
psql -X -h 127.0.0.1 -U humboldt_admin -d humboldt -v ON_ERROR_STOP=1
' <<'SQL'
DO $$
BEGIN
  IF current_setting('server_version_num')::int NOT BETWEEN 170000 AND 179999
     OR (SELECT extversion FROM pg_extension WHERE extname='postgis') NOT LIKE '3.7%'
     OR (SELECT count(*) FROM pg_extension WHERE extname IN ('postgis','vector','pg_trgm','pgcrypto')) <> 4
  THEN RAISE EXCEPTION 'unexpected extensions or PostgreSQL version'; END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('humboldt_research','humboldt_ingest')
      AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
  THEN RAISE EXCEPTION 'unsafe application role'; END IF;
  IF NOT has_column_privilege('humboldt_research','gov.meetings','event_id','SELECT')
     OR has_table_privilege('humboldt_research','gov.meetings','SELECT')
     OR has_table_privilege('humboldt_research','gov.meetings','INSERT,UPDATE,DELETE,TRUNCATE')
     OR has_schema_privilege('humboldt_research','core','CREATE')
     OR has_schema_privilege('humboldt_ingest','core','CREATE')
     OR has_table_privilege('humboldt_ingest','gov.meetings','TRUNCATE')
     OR NOT has_table_privilege('humboldt_ingest','gov.meetings','INSERT')
  THEN RAISE EXCEPTION 'unexpected application grants'; END IF;
END $$;
SQL

# Insert synthetic records using the actual non-admin ingestion login.
"${compose[@]}" exec -T db bash -ec '
export PGPASSWORD="$HUMBOLDT_INGEST_PASSWORD"
psql -X -h 127.0.0.1 -U humboldt_ingest -d humboldt -v ON_ERROR_STOP=1
' <<'SQL'
BEGIN;
INSERT INTO core.sources(source_key,name,source_type,base_url)
VALUES ('ci-fixture','Synthetic CI fixture','test','https://example.invalid/')
ON CONFLICT (source_key) DO UPDATE SET name=EXCLUDED.name;
INSERT INTO gov.meetings(event_id,source_id,body_name,event_date,agenda_url)
VALUES (900001,(SELECT id FROM core.sources WHERE source_key='ci-fixture'),
        'CI Fixture Board',CURRENT_DATE,'https://example.invalid/agenda')
ON CONFLICT (event_id) DO UPDATE SET body_name=EXCLUDED.body_name;
INSERT INTO gov.agenda_items(event_item_id,meeting_event_id,title)
VALUES (900002,900001,'Synthetic fixture public records marker')
ON CONFLICT (event_item_id) DO UPDATE SET title=EXCLUDED.title;
INSERT INTO audit.ingest_runs(source_id,finished_at,status,records_seen,records_written)
VALUES ((SELECT id FROM core.sources WHERE source_key='ci-fixture'),now(),'success',1,1);
COMMIT;
SQL

# Reader can SELECT but cannot bypass its grants by turning off read-only mode.
"${compose[@]}" exec -T db bash -ec '
export PGPASSWORD="$HUMBOLDT_READER_PASSWORD"
p=(psql -X -h 127.0.0.1 -U humboldt_research -d humboldt -v ON_ERROR_STOP=1)
test "$("${p[@]}" -Atq -c "SHOW default_transaction_read_only")" = on
test "$("${p[@]}" -Atq -c "SELECT count(event_id) FROM gov.meetings")" = 1
if "${p[@]}" -c "SET default_transaction_read_only=off" -c "DELETE FROM gov.meetings"; then
  echo "Reader unexpectedly has write access" >&2; exit 1
fi
if "${p[@]}" -c "SET default_transaction_read_only=off" -c "CREATE TABLE core.ci_forbidden(id int)"; then
  echo "Reader unexpectedly has DDL access" >&2; exit 1
fi
'

# Verify the actual HTTP API inside its container, without opening a LAN port.
"${compose[@]}" exec -T api python - <<'PY'
import json
import urllib.request

def get(path):
    with urllib.request.urlopen("http://127.0.0.1:8780" + path, timeout=10) as r:
        return json.load(r)

health = get("/health")
assert health["status"] == "ok" and health["meetings"] == 1, health
assert health["agenda_items"] == 1 and health["last_successful_ingest"], health
meetings = get("/v1/meetings?days_back=7")
assert len(meetings) == 1 and meetings[0]["agenda_url"] == "https://example.invalid/agenda"
items = get("/v1/agenda/search?q=Synthetic%20fixture")
assert len(items) == 1 and items[0]["event_item_id"] == 900002
assert items[0]["agenda_url"] == meetings[0]["agenda_url"]
assert len(get("/v1/ingest-runs")) == 1
print("Native PostgreSQL, restricted roles and HTTP query fixture passed")
PY

# Run the same real-login denial tests as the first research boundary PR.
"${compose[@]}" exec -T api python - < native/test_research_boundary.py

db_id="$("${compose[@]}" ps -q db)"
api_id="$("${compose[@]}" ps -q api)"
test -n "$db_id"
test -n "$api_id"
docker inspect --format '{{json .HostConfig.PortBindings}}' "$db_id" |
  python -c 'import json,sys; assert not json.load(sys.stdin), "DB port published"'
docker inspect --format '{{json .HostConfig.PortBindings}}' "$api_id" |
  python -c 'import json,sys; p=json.load(sys.stdin); assert list(p)==["8780/tcp"] and len(p["8780/tcp"])==1 and p["8780/tcp"][0]["HostIp"]=="127.0.0.1"'
