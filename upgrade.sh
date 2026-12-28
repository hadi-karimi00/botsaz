#!/usr/bin/env bash
# Upgrade an existing Compose installation without replacing .env or product data.
set -euo pipefail
cd "$(dirname "$0")"
test -s .env || { echo "First install: sudo bash install.sh" >&2; exit 1; }
docker compose config -q
docker compose --profile images build faoxima-image
docker compose --profile images build mirza-image
docker compose --profile images build pasargad-image
docker compose build sales-bot
umask 077
mkdir -p backups
dump="backups/platform-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose exec -T postgres sh -ec 'pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB"' > "$dump.tmp"
test -s "$dump.tmp"
mv "$dump.tmp" "$dump"
echo "PostgreSQL backup: $dump"
docker compose stop sales-bot api worker
if ! docker compose run --rm --no-deps migrate; then
  echo "Migration failed. Check the error before restarting. Keep $dump and .env." >&2
  exit 1
fi
docker compose up -d --no-deps --no-build --force-recreate provisioner api worker sales-bot
bash products/mirza/repair.sh
bash products/pasargad/upgrade-ui.sh
docker compose ps
