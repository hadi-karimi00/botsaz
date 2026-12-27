#!/usr/bin/env bash
# Existing customer containers keep their original image when Compose is upgraded.
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -f "$tmp/start.sh" "$tmp/miniapp.php"; rmdir "$tmp"' EXIT
install -m 0644 platform/{start.sh,miniapp.php} "$tmp/"
docker ps -aq --filter label=platform.managed=true | while read -r id; do
    info=$(docker inspect -f '{{.Name}} {{.Config.Image}} {{index .Config.Labels "platform.instance_slug"}} {{.State.Status}}' "$id")
    read -r name image slug status <<< "$info"
    [[ $image == botsaz/mirza:0.9.5-212cad3 && $slug =~ ^u-[a-f0-9]{20}$ && $name == "/fx-$slug" ]] || continue
    docker cp "$tmp/miniapp.php" "$id:/opt/mirza/miniapp.php"
    docker cp "$tmp/start.sh" "$id:/opt/mirza/start.sh"
    if [[ $status == running ]]; then
        docker exec --user www-data --workdir /var/www/mirza "$id" php /opt/mirza/miniapp.php </dev/null
    fi
    echo "Mini App updated: $name ($status)"
done
