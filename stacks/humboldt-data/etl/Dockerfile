ARG PYTHON_BASE=python:3.13-slim
FROM ${PYTHON_BASE}
LABEL org.opencontainers.image.source="https://github.com/BrentClothier/Playbooks"

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY humboldt_etl ./humboldt_etl

ENTRYPOINT ["python", "-m", "humboldt_etl.cli"]
