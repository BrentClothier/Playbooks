# Synthetic CI pilot only. Not the production HomeLab PCTX image.
ARG PYTHON_BASE=python:3.13-slim
FROM ${PYTHON_BASE} AS common
LABEL org.opencontainers.image.source="https://github.com/BrentClothier/Playbooks"

RUN pip install --no-cache-dir 'fastmcp==4.2.11' 'mcp==2.4.1' 'websockets==15.0.1' 'httpx>=0.28,<1'
WORKDIR /pilot
COPY diagnostics.py ./
ENV HOME=/tmp/pctx-home PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

FROM common AS diagnostics
LABEL org.opencontainers.image.description="Restricted HomeLab diagnostic MCP"
USER 10001:10001
CMD ["python", "/pilot/diagnostics.py"]

FROM common AS pctx
LABEL org.opencontainers.image.description="Authenticated HomeLab PCTX gateway"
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
COPY gateway.py run_gateway.py pctx-production.json ./
USER 10001:10001
CMD ["python", "/pilot/run_gateway.py"]

FROM pctx AS pilot
LABEL org.opencontainers.image.description="Isolated PCTX compatibility pilot; no real MCP connections"
COPY fixture.py smoke.py pctx.json diagnostic_fixture.py diagnostic_smoke.py pctx-diagnostics.json ./
CMD ["python", "/pilot/smoke.py"]
