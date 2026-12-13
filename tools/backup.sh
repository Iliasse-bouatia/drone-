#!/usr/bin/env bash
# Sauvegarde chiffrée (AES-256) de la base et des images.
# Usage : POTETS_BACKUP_PASSPHRASE=... tools/backup.sh [dossier_destination]
# Restauration : openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in FICHIER.enc | tar xz -C /
set -euo pipefail
cd "$(dirname "$0")/.."
DATA="${POTETS_DATA:-$PWD/data}"
DEST="${1:-$DATA/backups}"
: "${POTETS_BACKUP_PASSPHRASE:?Définir POTETS_BACKUP_PASSPHRASE}"
mkdir -p "$DEST"
STAMP=$(date +%Y%m%d_%H%M%S)
TMPDB="$DATA/potets_backup_$STAMP.db"
# copie cohérente de la base SQLite (même en cours d'utilisation)
python3 -c "import sqlite3,sys;s=sqlite3.connect(sys.argv[1]);d=sqlite3.connect(sys.argv[2]);s.backup(d);d.close()" "$DATA/potets.db" "$TMPDB"
tar cz -C / "${TMPDB#/}" "${DATA#/}/images" | \
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:POTETS_BACKUP_PASSPHRASE -out "$DEST/potetvision_$STAMP.tar.gz.enc"
rm -f -- "$TMPDB"
# rétention : 30 dernières sauvegardes
ls -1t "$DEST"/potetvision_*.tar.gz.enc 2>/dev/null | tail -n +31 | xargs -r rm -f --
echo "Sauvegarde : $DEST/potetvision_$STAMP.tar.gz.enc"
