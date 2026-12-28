#!/usr/bin/env bash
# Bot-Hosting Platform installer for Ubuntu 22.04/24.04.
# Installs Docker + Compose plugin, opens web ports on active ufw, builds .env
# interactively (generating secrets when left blank), and starts the stack.
#
#   sudo bash install.sh           # interactive
#   sudo ASSUME_YES=1 bash install.sh   # supply PANEL_DOMAIN and Telegram credentials via environment
set -euo pipefail

cd "$(dirname "$0")"
ASSUME_YES="${ASSUME_YES:-0}"

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run as root: sudo bash install.sh"
command -v apt-get >/dev/null || die "apt-get not found — this installer targets Ubuntu/Debian."

export DEBIAN_FRONTEND=noninteractive
if ! command -v openssl >/dev/null || ! command -v curl >/dev/null || ! command -v python3 >/dev/null || ! test -s /etc/ssl/certs/ca-certificates.crt; then
  apt-get update -qq
  apt-get install -y -qq ca-certificates openssl curl python3
fi

check_domain() {
  local host="$1" label
  [[ ${#host} -le 253 && "$host" =~ ^[a-z0-9.-]+\.[a-z]{2,63}$ ]] || die "Expected bot.example.com"
  local -a labels
  IFS=. read -ra labels <<< "$host"
  for label in "${labels[@]}"; do
    [[ "$label" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "Invalid DNS label in hostname"
  done
}

check_telegram() {
  local token="$1"
  [[ "$token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || die "Invalid Telegram token"
  printf 'url = "https://api.telegram.org/bot%s/getWebhookInfo"\n' "$token" |
    curl --config - --silent --fail --max-time 15 |
    python3 -c 'import json,sys
data=json.loads(sys.stdin.read() or "{}")
sys.exit(0 if data.get("ok") and data["result"].get("url") == "" else 1)' ||
    die "Check Telegram access and token. The sales bot must not have an existing webhook."
}

# ── .env ──────────────────────────────────────────────────────────────────────
rand_hex() { openssl rand -hex 24; }

prompt_env() { # name default [secret]
  local name="$1" default="$2" secret="${3:-}" value=""
  if [ "$ASSUME_YES" = "1" ]; then
    printf -v "$name" '%s' "$default"; return
  fi
  if [ -n "$secret" ]; then
    local hint="(hidden)"
    read -rsp "$name $hint: " value || true; echo
  else
    read -rp "$name [$default]: " value || true
  fi
  printf -v "$name" '%s' "${value:-$default}"
}

if [ -f .env ]; then
  info ".env already exists — keeping keys and data."
  check_telegram "$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' .env)"
else
  info "Enter your domain, sales bot token and numeric Telegram admin ID."
  prompt_env PANEL_DOMAIN "${PANEL_DOMAIN:-}"
  PANEL_DOMAIN="${PANEL_DOMAIN,,}"
  PANEL_DOMAIN="${PANEL_DOMAIN#https://}"
  PANEL_DOMAIN="${PANEL_DOMAIN%/}"
  PANEL_DOMAIN="${PANEL_DOMAIN%.}"
  check_domain "$PANEL_DOMAIN"
  INSTANCE_MODE=webhook
  POSTGRES_PASSWORD="$(rand_hex)"
  REDIS_PASSWORD="$(rand_hex)"
  MARIADB_ROOT_PASSWORD="$(rand_hex)"
  MARIADB_PROVISIONER_PASSWORD="$(rand_hex)"
  PROVISIONER_API_KEY="$(rand_hex)"
  prompt_env TELEGRAM_BOT_TOKEN "${TELEGRAM_BOT_TOKEN:-}" secret
  prompt_env TELEGRAM_OWNER_IDS "${TELEGRAM_OWNER_IDS:-}"
  [[ "$TELEGRAM_BOT_TOKEN" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || die "Sales bot token required"
  [[ "$TELEGRAM_OWNER_IDS" =~ ^[1-9][0-9]*(,[1-9][0-9]*)*$ ]] || die "Owner Telegram ID required"
  check_telegram "$TELEGRAM_BOT_TOKEN"
  # Fernet key: 32 random bytes, urlsafe base64.
  FIELD_ENCRYPTION_KEY="$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n')"
  umask 077
  env_file="$(mktemp .env.XXXXXXXX)"
  cat > "$env_file" <<EOF
COMPOSE_PROJECT_NAME=botsaz
PANEL_DOMAIN=${PANEL_DOMAIN}
EDGE_MODE=direct
CLOUDFLARE_TUNNEL_TOKEN=
TRAEFIK_HTTP_PORT=80
TRAEFIK_HTTPS_PORT=443
POSTGRES_DB=platform
POSTGRES_USER=platform
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
REDIS_PASSWORD=${REDIS_PASSWORD}
MARIADB_ROOT_PASSWORD=${MARIADB_ROOT_PASSWORD}
MARIADB_PROVISIONER_USER=provisioner
MARIADB_PROVISIONER_PASSWORD=${MARIADB_PROVISIONER_PASSWORD}
CUSTOMER_DB_MAX_USER_CONNECTIONS=20
TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN}
TELEGRAM_OWNER_IDS=${TELEGRAM_OWNER_IDS}
INSTANCE_MODE=${INSTANCE_MODE}
MANUAL_CARD_NUMBER=
FIELD_ENCRYPTION_KEY=${FIELD_ENCRYPTION_KEY}
PROVISIONER_API_KEY=${PROVISIONER_API_KEY}
FAOXIMA_IMAGE=botsaz/faoxima:1.4.1-0112fa6
PRODUCT_URL_PATH=faoxima
EOF
  mv "$env_file" .env
  chmod 600 .env
  info ".env written (chmod 600)."
fi

# ── Start ─────────────────────────────────────────────────────────────────────
# NOTE: never `docker compose pull` the whole project — local images
# (botsaz/app, botsaz/faoxima) don't exist on Docker Hub and pull fails.
# `up --build` pulls remote images and builds local ones as needed.
# The app cannot report failures if Compose never starts its containers.
notify_install_failure() {
  local token owners owner
  token="$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' .env | head -n1)"
  owners="$(sed -n 's/^TELEGRAM_OWNER_IDS=//p' .env | head -n1)"
  [[ "$token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || return 0
  local -a ids
  IFS=, read -ra ids <<< "$owners"
  for owner in "${ids[@]}"; do
    [[ "$owner" =~ ^[0-9]+$ ]] || continue
    printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" |
      curl --config - --silent --fail --max-time 8 --output /dev/null \
        --data-urlencode "chat_id=$owner" --data-urlencode "text=$1" ||
      warn "Could not deliver startup alert. Check bot credentials and /start."
  done
}

domain="$(sed -n 's/^PANEL_DOMAIN=//p' .env)"
check_domain "$domain"
fail_install() {
  notify_install_failure "$1"
  die "$1"
}
getent ahosts "$domain" >/dev/null || fail_install "دامنه $domain پیدا نشد. رکورد A را در Cloudflare در حالت DNS only تنظیم کن و دوباره نصب را اجرا کن."
trap 'fail_install "نصب در خط $LINENO متوقف شد. خروجی ترمینال را بررسی کن."' ERR
# ── Docker ────────────────────────────────────────────────────────────────────
if ! command -v docker >/dev/null 2>&1; then
  info "Installing Docker Engine…"
  apt-get update -qq
  apt-get install -y -qq ca-certificates curl gnupg >/dev/null
  curl -fsSL https://get.docker.com | sh >/dev/null
fi
docker compose version >/dev/null 2>&1 || {
  warn "docker compose plugin missing; installing docker-compose-v2…"
  apt-get update -qq && apt-get install -y -qq docker-compose-v2
}
systemctl enable --now docker >/dev/null 2>&1 || service docker start
info "Docker: $(docker --version) / $(docker compose version | head -1)"

# Preserve existing SSH and firewall policy.
if command -v ufw >/dev/null && ufw status | grep -q '^Status: active'; then
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
fi

chmod 755 docker/mariadb/{conf.d,init}
chmod 644 docker/mariadb/conf.d/platform.cnf
chmod 755 docker/mariadb/init/10-provisioner-user.sh
docker compose config -q
info "Building application and Faoxima…"
docker compose --profile images build faoxima-image
docker compose --profile images build mirza-image
docker compose --profile images build pasargad-image
docker compose build sales-bot
docker compose up -d --no-build traefik api
info "Waiting up to 3 minutes for Let's Encrypt and https://$domain …"
deadline=$((SECONDS+180))
until curl --noproxy '*' -fs --max-time 5 --resolve "$domain:443:127.0.0.1" "https://$domain/health" | grep -q '"ok":true' &&
      curl -fs --max-time 5 "https://$domain/" | grep 'telegram-web-app.js' >/dev/null; do
  (( SECONDS < deadline )) || fail_install "گواهی یا وب‌اپ $domain آماده نشد. رکوردهای A و AAAA، حالت DNS only و پورت‌های ۸۰ و ۴۴۳ را بررسی کن. پس از اصلاح، sudo bash install.sh را دوباره اجرا کن. گزارش‌ها با docker compose logs traefik api در دسترس‌اند."
  sleep 5
done
docker compose up -d --no-deps --no-build worker sales-bot
docker compose exec -T api python -c 'import asyncio,sys
from app.services import readiness
errors=asyncio.run(readiness.inspect())
if errors: sys.exit(readiness.report(errors))'
deadline=$((SECONDS+90))
until docker compose exec -T sales-bot test -f /tmp/seller-ready 2>/dev/null &&
      docker compose ps --status running --services | grep -qx worker; do
  (( SECONDS < deadline )) || fail_install "ربات یا سرویس صورتحساب آماده نشد. docker compose logs sales-bot worker را بررسی کن."
  sleep 3
done
docker compose ps
info "HTTPS verified. Open https://$domain/ and send /start to your sales bot."
