#!/usr/bin/env bash
# Sync a MacBook's Photos and Documents to the Synology NAS staging area.
# Install once per Mac; run daily via the accompanying LaunchAgent.
#
# Usage: ./sync_mac_to_nas.sh <mac-name>
#   e.g. ./sync_mac_to_nas.sh MacBook-Personal
#
# Prerequisites:
#   1. Set NAS_HOST and NAS_USER below.
#   2. Copy your public SSH key to the NAS:
#        ssh-copy-id -i ~/.ssh/id_ed25519.pub nas-user@nas.local
#   3. chmod +x sync_mac_to_nas.sh

set -euo pipefail

# ── Configuration ────────────────────────────────────────────────────────────
NAS_HOST="nas.local"          # or use the IP: 192.168.1.x
NAS_USER="nas-user"           # your Synology username
NAS_STAGING_PHOTOS="/volume1/Staging/Photos"
NAS_STAGING_DOCS="/volume1/Staging/Docs"
LOG_FILE="${HOME}/Library/Logs/nas-sync.log"

MAC_NAME="${1:?Usage: $0 <mac-name>}"

# ── Helpers ───────────────────────────────────────────────────────────────────
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"; }

run_rsync() {
    local src="$1"
    local dest="$2"
    shift 2
    local extra_excludes=("$@")

    rsync \
        --archive \
        --compress \
        --partial \
        --human-readable \
        --exclude='.DS_Store' \
        --exclude='*.tmp' \
        --exclude='*.part' \
        --exclude='.Spotlight-V100' \
        --exclude='.Trashes' \
        --exclude='node_modules/' \
        --exclude='.git/' \
        --exclude='Caches/' \
        --exclude='com.apple.TimeMachine*' \
        "${extra_excludes[@]+"${extra_excludes[@]}"}" \
        "$src" \
        "${NAS_USER}@${NAS_HOST}:${dest}/${MAC_NAME}/" \
        2>&1 | tee -a "$LOG_FILE"
}

# ── Reachability check ────────────────────────────────────────────────────────
if ! ssh -q -o BatchMode=yes -o ConnectTimeout=5 \
        "${NAS_USER}@${NAS_HOST}" exit 2>/dev/null; then
    log "NAS ${NAS_HOST} not reachable — skipping sync"
    exit 0
fi

log "Starting sync for ${MAC_NAME} → ${NAS_HOST}"

# ── Photos ────────────────────────────────────────────────────────────────────
# iCloud Photos library originals (adjust path if library lives elsewhere)
PHOTOS_LIB="${HOME}/Pictures/Photos Library.photoslibrary/originals"
if [[ -d "$PHOTOS_LIB" ]]; then
    log "Syncing Photos library originals…"
    run_rsync "$PHOTOS_LIB/" "$NAS_STAGING_PHOTOS" \
        "--exclude=Thumbnails/" \
        "--exclude=resources/" \
        "--exclude=private/"
else
    # Fallback: sync the whole Pictures folder
    log "Photos library not found, syncing ~/Pictures instead…"
    run_rsync "${HOME}/Pictures/" "$NAS_STAGING_PHOTOS"
fi

# ── Documents ─────────────────────────────────────────────────────────────────
log "Syncing Documents…"
run_rsync "${HOME}/Documents/" "$NAS_STAGING_DOCS" \
    "--exclude=Virtual Machines/" \
    "--exclude='*.vmdk'" \
    "--exclude='*.iso'" \
    "--max-size=500m"

log "Sync complete for ${MAC_NAME}"
