#!/usr/bin/env bash
set -euo pipefail

backup_dir="/opt/yicun/backups"
timestamp="$(date +%Y%m%d-%H%M%S)"
backup_file="${backup_dir}/yicun-${timestamp}.sql.gz"

mkdir -p "$backup_dir"
chmod 700 "$backup_dir"
umask 077

mysqldump \
  --protocol=socket \
  --user=root \
  --single-transaction \
  --quick \
  --routines \
  --triggers \
  --default-character-set=utf8mb4 \
  yicun | gzip > "$backup_file"

test -s "$backup_file"
printf '%s\n' "$backup_file"
