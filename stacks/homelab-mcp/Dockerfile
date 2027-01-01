FROM python:3.13-slim

LABEL org.opencontainers.image.source="https://github.com/BrentClothier/Playbooks"
LABEL org.opencontainers.image.description="HomeLab administrative MCP server with bounded diagnostics and guarded operations"

WORKDIR /app

RUN addgroup --system mcp \
    && adduser --system --ingroup mcp mcp \
    && mkdir -p /data \
    && chown mcp:mcp /data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=mcp:mcp server.py truenas_read.py truenas_nvme.py truenas_abs_nvme.py truenas_catalog_upgrade.py truenas_snapshot_audit.py truenas_rolling_update.py truenas_pctx_release.py truenas_operations_diagnostics.py truenas_recovery_readiness.py truenas_ha_vm.py truenas_ha_lifecycle.py truenas_routine_backup.py truenas_snapshot_backup.py homelab_functional.py semaphore_bootstrap.py semaphore_policy.py unifi_network_read.py authentik_read.py homeassistant_read.py romm_read.py homeassistant_energy.py .

USER mcp

EXPOSE 8000 5514/udp

CMD ["python", "server.py"]
