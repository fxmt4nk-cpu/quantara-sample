#!/usr/bin/env bash
# Persistent Read-Only SSH Tunnel to Gateway VPS (ADR-23 Compliant)
set -euo pipefail

# Decouple gateway host IP to environment configuration
if [ -f "/opt/quantara/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source /opt/quantara/.env 2>/dev/null || true
    set +a
fi

GATEWAY_HOST="${QUANTARA_GATEWAY_INTERNAL_IP:-${GATEWAY_HOST:-127.0.0.1}}"
GATEWAY_USER="jay"
LOCAL_PORT="8002"
REMOTE_PORT="8001"

echo "[$(date -u)] Starting persistent read-only tunnel to ${GATEWAY_USER}@${GATEWAY_HOST}:${REMOTE_PORT} on local port ${LOCAL_PORT}..."

while true; do
    if ! ss -tulpn | grep -q ":${LOCAL_PORT} "; then
        echo "[$(date -u)] Port ${LOCAL_PORT} not listening. Spawning SSH tunnel..."
        ssh -N \
            -o ServerAliveInterval=15 \
            -o ServerAliveCountMax=3 \
            -o ExitOnForwardFailure=yes \
            -o StrictHostKeyChecking=accept-new \
            -L "127.0.0.1:${LOCAL_PORT}:127.0.0.1:${REMOTE_PORT}" \
            "${GATEWAY_USER}@${GATEWAY_HOST}" || true
        echo "[$(date -u)] SSH tunnel exited. Reconnecting in 3 seconds..."
        sleep 3
    else
        sleep 10
    fi
done
