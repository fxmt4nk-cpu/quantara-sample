#!/usr/bin/env bash
# ==============================================================================
# QUANTARA DISASTER RECOVERY & OFF-WORKSPACE SNAPSHOT BACKUP
# ==============================================================================
# Creates a permission-restricted (0700/0600) backup outside the git workspace:
#   - PostgreSQL quantara_dev custom-format dump (pg_dump -Fc)
#   - Runtime secrets (.env, .env.test, ~/.config/quantara/)
#   - Mutable factory queue/bandit/rules JSON snapshots
# Keeps the newest 7 snapshots and verifies dump integrity before returning.
# NEVER store or copy these archives inside git working directories.
# ==============================================================================

set -euo pipefail

BACKUP_ROOT="${QUANTARA_BACKUP_DIR:-$HOME/quantara-backups}"
REPO_DIR="/opt/quantara"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
DEST_DIR="${BACKUP_ROOT}/snapshot_${TS}"
KEEP_COUNT="${QUANTARA_BACKUP_KEEP:-7}"

umask 077
mkdir -p "${DEST_DIR}"
chmod 700 "${BACKUP_ROOT}" "${DEST_DIR}"

# 1. PostgreSQL live database dump (no data modified)
set -a
# shellcheck source=/dev/null
source "${REPO_DIR}/.env"
set +a
DB_URL_PG="${QUANTARA_DATABASE_URL/postgresql+psycopg:/postgresql:}"
pg_dump -Fc --no-owner --no-acl -d "${DB_URL_PG}" -f "${DEST_DIR}/quantara_dev.dump"
pg_restore -l "${DEST_DIR}/quantara_dev.dump" >/dev/null

# 2. Restricted archive of secrets and mutable state (never printed)
STAGE_LIST=()
for f in "${REPO_DIR}/.env" "${REPO_DIR}/.env.test" \
         "${REPO_DIR}/data/stage2_queue.json" \
         "${REPO_DIR}/data/bandit_state.json" \
         "${REPO_DIR}/data/provenance_rules.json"; do
  if [ -f "$f" ]; then
    STAGE_LIST+=("$f")
  fi
done
if [ -d "${HOME}/.config/quantara" ]; then
  STAGE_LIST+=("${HOME}/.config/quantara")
fi

tar -czf "${DEST_DIR}/secrets_and_state.tar.gz" "${STAGE_LIST[@]}"
chmod 600 "${DEST_DIR}/quantara_dev.dump" "${DEST_DIR}/secrets_and_state.tar.gz"
sha256sum "${DEST_DIR}/quantara_dev.dump" "${DEST_DIR}/secrets_and_state.tar.gz" > "${DEST_DIR}/SHA256SUMS"
chmod 600 "${DEST_DIR}/SHA256SUMS"

# 3. Prune old snapshots beyond KEEP_COUNT
mapfile -t SNAPSHOTS < <(ls -1dt "${BACKUP_ROOT}"/snapshot_* 2>/dev/null || true)
if [ "${#SNAPSHOTS[@]}" -gt "${KEEP_COUNT}" ]; then
  for old_snap in "${SNAPSHOTS[@]:${KEEP_COUNT}}"; do
    rm -rf "${old_snap}"
  done
fi

echo "Backup verified at ${DEST_DIR} (dumpsize=$(du -sh "${DEST_DIR}" | awk '{print $1}'))"
