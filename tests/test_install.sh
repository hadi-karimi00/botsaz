#!/usr/bin/env bash
# Simulate a clean VPS without contacting Telegram, changing the host or starting Docker.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cp install.sh "$tmp"
cp -r docker "$tmp"
cd "$tmp"
id() { echo 0; }
getent() { return 0; }
systemctl() { return 0; }
ufw() { echo inactive; }
docker() {
  echo "$*" >> calls
  if [[ "$*" == "compose ps --status running --services" ]]; then echo worker; fi
}
curl() {
  case "$*" in
    *--config*) cat >/dev/null; echo '{"ok":true,"result":{"url":""}}' ;;
    */health*) echo '{"ok":true}' ;;
    *) echo 'telegram-web-app.js' ;;
  esac
}
export -f id getent systemctl ufw docker curl
export ASSUME_YES=1 TELEGRAM_BOT_TOKEN=123:test TELEGRAM_OWNER_IDS=456
for host in 'x..org' 'https://test.org/path' 'a-.org' 'a:80' '127.0.0.1'; do
  if PANEL_DOMAIN="$host" bash install.sh >/dev/null 2>&1; then exit 1; fi
  test ! -f .env
done
PANEL_DOMAIN=https://Bot.Example.org/ bash install.sh
grep -qx 'PANEL_DOMAIN=bot.example.org' .env
test "$(stat -c '%a' .env)" = 600
grep -q 'worker sales-bot' calls
cp .env original
bash install.sh
cmp original .env
