#!/usr/bin/env bash
# Secure runner for Hermes Alpha Orchestrator
# Loads secrets from outside the repository without printing or leaking values.
set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$HOME/.config/quantara/research.env"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
fi

export PYTHONPATH="${SCRIPT_DIR}:${SCRIPT_DIR}/src"
cd "${SCRIPT_DIR}"

exec "${SCRIPT_DIR}/.venv-host/bin/python3" "${SCRIPT_DIR}/scripts/run_hermes_alpha_orchestrator.py" --all-pairs --sprint-timeout 600.0
