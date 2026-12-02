#!/usr/bin/env bash
# ==============================================================================
# QUANTARA INSTITUTIONAL DAEMON RESTART PROCEDURE (FOUNDER MANUAL USE)
# ==============================================================================
# This script stops and cleanly restarts Quantara paper and research daemons
# to reload fresh repository bytecode and prevent stale in-memory execution.
#
# HARD INVARIANT: Live capital is forbidden. Dev and paper trading only.
# ==============================================================================

set -euo pipefail

REPO_DIR="/opt/quantara"
VENV_PYTHON="${REPO_DIR}/.venv-host/bin/python3"
LOG_DIR="${REPO_DIR}/log"

mkdir -p "${LOG_DIR}"
cd "${REPO_DIR}"

echo "=================================================================="
echo "🔄 QUANTARA DAEMON RESTART PROCEDURE"
echo "=================================================================="
echo "Repo:   ${REPO_DIR}"
echo "Commit: $(git rev-parse --short HEAD)"
echo "Branch: $(git rev-parse --abbrev-ref HEAD)"
echo "Time:   $(date -u +"%Y-%m-%d %H:%M:%SZ")"
echo "=================================================================="

# 1. Gracefully stop existing background tmux sessions if active
echo "Stopping existing daemon tmux sessions..."
tmux kill-session -t paper-pipeline 2>/dev/null || true
tmux kill-session -t hermes-orchestrator 2>/dev/null || true
tmux kill-session -t lifecycle-supervisor 2>/dev/null || true
tmux kill-session -t strategy-crawler 2>/dev/null || true
tmux kill-session -t admin-bot 2>/dev/null || true

# Kill orphaned python daemon runners if still active
pkill -f "run_paper_pipeline.py" 2>/dev/null || true
pkill -f "run_lifecycle_supervisor.py" 2>/dev/null || true
pkill -f "run_hermes_alpha_orchestrator.py" 2>/dev/null || true
pkill -f "run_strategy_crawler.py" 2>/dev/null || true
pkill -f "run_admin_bot.py" 2>/dev/null || true

sleep 2

# 2. Restart Paper Pipeline in dedicated tmux session (Live Feed mode, $100k account)
echo "Starting paper-pipeline daemon in tmux session 'paper-pipeline'..."
tmux new-session -d -s paper-pipeline \
  "cd ${REPO_DIR} && ${VENV_PYTHON} scripts/run_paper_pipeline.py --continuous --interval 60 --mode live_feed --account-id a0000000-0000-4000-8000-000000000002 >> ${LOG_DIR}/paper_pipeline.log 2>&1"

# 3. Restart Lifecycle Supervisor in dedicated tmux session
echo "Starting lifecycle-supervisor daemon in tmux session 'lifecycle-supervisor'..."
tmux new-session -d -s lifecycle-supervisor \
  "cd ${REPO_DIR} && ${VENV_PYTHON} scripts/run_lifecycle_supervisor.py --interval 60 >> ${LOG_DIR}/lifecycle_supervisor.log 2>&1"

# 4. Restart Hermes Orchestrator in dedicated tmux session
echo "Starting hermes-orchestrator daemon in tmux session 'hermes-orchestrator'..."
tmux new-session -d -s hermes-orchestrator \
  "cd ${REPO_DIR} && if [ -f ~/.config/quantara/research.env ]; then set -a; source ~/.config/quantara/research.env; set +a; fi && ${VENV_PYTHON} scripts/run_hermes_alpha_orchestrator.py --all-pairs >> ${LOG_DIR}/hermes_orchestrator.log 2>&1"

# 5. Restart Strategy Crawler in dedicated tmux session
echo "Starting strategy-crawler daemon in tmux session 'strategy-crawler'..."
tmux new-session -d -s strategy-crawler \
  "cd ${REPO_DIR} && if [ -f ~/.config/quantara/research.env ]; then set -a; source ~/.config/quantara/research.env; set +a; fi && ${VENV_PYTHON} scripts/run_strategy_crawler.py --continuous --interval 300 >> ${LOG_DIR}/strategy_crawler.log 2>&1"

# 6. Do NOT start admin-bot (@quantara0_bot) on Research Node:
# @quantara0_bot runs exclusively on Gateway VPS (quantara-gateway.service) per
# docs/QUANTARA_SYSTEM_HANDBOOK.md & ADR-23; Research Node runs @quantara2_bot
# (quantara-strategy-bot.service). Starting admin-bot here causes Telegram 409 Conflict.
echo "Skipping admin-bot on Research Node (@quantara0_bot runs exclusively on Gateway VPS)."

echo "=================================================================="
echo "✅ Restart initiated for paper-pipeline, lifecycle-supervisor, hermes-orchestrator, and strategy-crawler."
echo "Check daemon health with: python3 scripts/check_daemon_health.py"
echo "Inspect paper pipeline logs with: tail -f ${LOG_DIR}/paper_pipeline.log"
echo "=================================================================="
