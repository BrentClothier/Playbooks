# Synthetic CI pilot only. Not the production HomeLab PCTX image.
ARG PYTHON_BASE=python:3.13-slim
FROM ${PYTHON_BASE}
LABEL org.opencontainers.image.source="https://github.com/BrentClothier/Playbooks"
LABEL org.opencontainers.image.description="Isolated PCTX compatibility pilot; no real MCP connections"
# Exact official Linux x86_64 release asset and published SHA-256.
RUN python - <<'PY'
import hashlib
import io
from pathlib import Path
import tarfile
import urllib.request

url = "https://github.com/portofcontext/pctx/releases/download/v1.0.0/pctx-x86_64-unknown-linux-gnu.tar.gz"
expected = "5bf1dc5d6931a16078bdaefb8586f37b332bb1ce9ccd4086916608f523e0373d"
with urllib.request.urlopen(url, timeout=60) as response:
    data = response.read(256 * 1024 * 1024 + 1)
assert len(data) <= 256 * 1024 * 1024
assert hashlib.sha256(data).hexdigest() == expected
with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
    matches = [m for m in archive.getmembers() if Path(m.name).name == "pctx" and m.isfile()]
    assert len(matches) == 1
    target = Path("/usr/local/bin/pctx")
    with archive.extractfile(matches[0]) as source:
        target.write_bytes(source.read())
    target.chmod(0o755)
PY
# Match the deployed HomeLab framework's major-version range; CI reports exact
# installed versions. This pilot is not a fully locked production build.
RUN pip install --no-cache-dir 'fastmcp>=4,<5' 'websockets>=15,<16' 'httpx>=0.28,<1'
WORKDIR /pilot
COPY fixture.py smoke.py pctx.json diagnostics.py diagnostic_fixture.py diagnostic_smoke.py pctx-diagnostics.json ./
ENV HOME=/tmp/pctx-home PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
CMD ["python", "/pilot/smoke.py"]
