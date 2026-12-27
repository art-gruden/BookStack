#!/usr/bin/env bash
# Резервна копія BookStack: база, .env, налаштування груп. Запускається щодня таймером bookstack-backup.
# Файли (аудіо, картинки) сюди НЕ входять, бо копія на тому ж диску лише з'їла б місце: див. README, «Резервні копії».
set -euo pipefail
DEST="${BACKUP_DIR:-/var/backups/bookstack}"
KEEP="${BACKUP_KEEP:-14}"

umask 077
mkdir -p "$DEST"
TMP="$(mktemp -d "$DEST/.tmp.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
mkdir "$TMP/data"

DUMP="$(command -v mariadb-dump || command -v mysqldump)"
"$DUMP" --single-transaction --quick --default-character-set=utf8mb4 bookstack > "$TMP/data/bookstack.sql"
cp /opt/bookstack/.env "$TMP/data/bookstack.env"
cp /opt/bookstack/version "$TMP/data/version"
cp -r /etc/bookstack-lessons "$TMP/data/bookstack-lessons"
[ ! -f /var/lib/bookstack-lessons/state.json ] || cp /var/lib/bookstack-lessons/state.json "$TMP/data/state.json"

OUT="$DEST/bookstack-$(date +%Y%m%d-%H%M%S).tar.gz"
tar -C "$TMP/data" -czf "$TMP/archive.tar.gz" .
mv "$TMP/archive.tar.gz" "$OUT"
find "$DEST" -maxdepth 1 -name 'bookstack-*.tar.gz' | sort -r | tail -n +"$((KEEP + 1))" | xargs -r rm -f
echo "$OUT"
