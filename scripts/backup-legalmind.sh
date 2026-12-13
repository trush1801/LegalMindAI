#!/usr/bin/env bash
set -euo pipefail

# LegalMind AI — Non-Destructive Backup Script (Phase 8 — DR)
# Backs up MongoDB collections, Qdrant snapshot, and uploaded storage/reports.

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_ROOT="${BACKUP_ROOT:-$PROJECT_ROOT/backups}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET_DIR="$BACKUP_ROOT/$TIMESTAMP"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

MONGODB_URI="${MONGODB_URI:-mongodb://127.0.0.1:27018/legalmind}"
QDRANT_URL="${QDRANT_URL:-http://127.0.0.1:6333}"
QDRANT_COLLECTION="${QDRANT_COLLECTION:-legalmind_documents}"

mkdir -p "$TARGET_DIR/mongodb" "$TARGET_DIR/qdrant" "$TARGET_DIR/files"

echo "[1/4] MongoDB backup -> $TARGET_DIR/mongodb"
if command -v mongodump >/dev/null 2>&1; then
  mongodump --uri="$MONGODB_URI" --archive="$TARGET_DIR/mongodb/legalmind.archive.gz" --gzip
else
  echo "WARN: mongodump not installed; skipping binary dump."
fi

echo "[2/4] Qdrant snapshot -> $TARGET_DIR/qdrant"
if command -v curl >/dev/null 2>&1; then
  SNAP_RESP=$(curl -sS -X POST "$QDRANT_URL/collections/$QDRANT_COLLECTION/snapshots" || true)
  echo "$SNAP_RESP" > "$TARGET_DIR/qdrant/snapshot_meta.json"
fi

echo "[3/4] Storage & Reports archive -> $TARGET_DIR/files"
if [ -d "$PROJECT_ROOT/storage" ]; then
  tar -czf "$TARGET_DIR/files/storage.tar.gz" -C "$PROJECT_ROOT" storage
fi
if [ -d "$PROJECT_ROOT/reports" ]; then
  tar -czf "$TARGET_DIR/files/reports.tar.gz" -C "$PROJECT_ROOT" reports
fi

echo "[4/4] Pruning backups older than $RETENTION_DAYS days"
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -mtime +"$RETENTION_DAYS" -exec rm -rf {} + 2>/dev/null || true

echo "Backup complete: $TARGET_DIR"
