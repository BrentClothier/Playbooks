#!/usr/bin/env bash
# Disposable GitHub-hosted runner only. No real infrastructure or secrets.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
cd "$(dirname "$0")"
docker pull python:3.13-slim
base="$(docker image inspect --format '{{index .RepoDigests 0}}' python:3.13-slim)"
echo "Base: $base"
for target in diagnostics pctx; do
  docker build --build-arg "PYTHON_BASE=$base" --target "$target" -t "homelab-$target:ci" .
done
export HOMELAB_DIAGNOSTICS_IMAGE=homelab-diagnostics:ci HOMELAB_PCTX_IMAGE=homelab-pctx:ci
export DIAGNOSTICS_TRUENAS_URL=https://fixture.invalid DIAGNOSTICS_TRUENAS_USERNAME=fixture-reader DIAGNOSTICS_TRUENAS_API_KEY=synthetic-only
export DIAGNOSTICS_BEARER_TOKEN="$(openssl rand -hex 32)" PCTX_INGRESS_TOKEN="$(openssl rand -hex 32)"
scratch="$(mktemp -d)"
override="$scratch/ci.yml"
# Only the diagnostic fixture is mounted in CI. All networks are internal.
cat > "$override" <<EOF
services:
  diagnostics:
    command: ["python", "/pilot/diagnostic_fixture.py"]
    environment:
      CI_FIXTURE_BIND: "0.0.0.0"
    volumes:
      - "$PWD/diagnostic_fixture.py:/pilot/diagnostic_fixture.py:ro"
networks:
  nas_read:
    internal: true
EOF
base_compose=(docker compose -p homelab-pctx-release-ci -f compose.production.yml)
compose=("${base_compose[@]}" -f "$override")
cleanup() {
  "${compose[@]}" down --volumes --remove-orphans || true
  rm -f "$override"
  rmdir "$scratch"
}
trap cleanup EXIT
"${base_compose[@]}" config --format json | python3 -c '
import json,sys
m=json.load(sys.stdin)
assert set(m["services"]) == {"pctx","diagnostics"}
assert set(m["networks"]) == {"execution","nas_read"}
assert m["networks"]["execution"]["internal"] is True
p,d=m["services"]["pctx"],m["services"]["diagnostics"]
assert set(p["networks"]) == {"execution"}
assert set(d["networks"]) == {"execution","nas_read"}
assert set(p["environment"]) == {"DIAGNOSTICS_BEARER_TOKEN","PCTX_INGRESS_TOKEN"}
assert set(d["environment"]) == {"DIAGNOSTICS_TRUENAS_URL","DIAGNOSTICS_TRUENAS_USERNAME","DIAGNOSTICS_TRUENAS_API_KEY","DIAGNOSTICS_BEARER_TOKEN"}
for s in (p,d):
    assert not s.get("ports") and not s.get("volumes") and not s.get("privileged")
    assert not s.get("network_mode") and s["read_only"] is True and s["cap_drop"] == ["ALL"]
print("Production candidate Compose boundary validated")
'
"${compose[@]}" up -d --wait --wait-timeout 120
for net in execution nas_read; do
  test "$(docker network inspect --format '{{.Internal}}' "homelab-pctx-release-ci_$net")" = true
done
"${compose[@]}" exec -T -e PCTX_INGRESS_TOKEN diagnostics python - < release_smoke.py
