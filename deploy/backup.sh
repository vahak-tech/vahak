#!/bin/sh
# A consistent copy of everything the server keeps, once a day. Keeps the last 14.
#   - the database, copied by SQLite itself, so it is whole even while the server writes
#   - the signed bundles and the session secret
# The signing key (pilot.key) is NOT here on purpose: keep it somewhere else, offline.
set -eu
DATA="${VAHAK_DATA_DIR:-/var/lib/vahak}"
DEST="${VAHAK_BACKUP_DIR:-/var/backups/vahak}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$DEST"
# Python's own sqlite3 module, so no extra tool needs installing.
python3 - "$DATA/vahak.db" "$WORK/vahak.db" <<'PY'
import sqlite3, sys
source, target = sqlite3.connect(sys.argv[1], timeout=30), sqlite3.connect(sys.argv[2])
source.backup(target)
if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
    sys.exit("the backup is damaged")
PY
if [ -d "$DATA/bundles" ]; then cp -a "$DATA/bundles" "$WORK/bundles"; fi
if [ -f "$DATA/secret.key" ]; then cp -a "$DATA/secret.key" "$WORK/secret.key"; fi
umask 077
tar -C "$WORK" -czf "$DEST/vahak-$STAMP.tar.gz" .
ls -1t "$DEST"/vahak-*.tar.gz | tail -n +15 | xargs -r rm --
echo "wrote $DEST/vahak-$STAMP.tar.gz"
