#!/usr/bin/env bash
# Existing customer containers keep their original image when Compose is upgraded.
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -f "$tmp/compat.sh" "$tmp/compat.sed" "$tmp/platform-entrypoint.sh" "$tmp/nginx.conf" "$tmp/start.sh" "$tmp/miniapp.php"; rmdir "$tmp"' EXIT
install -m 0644 platform/{start.sh,miniapp.php,nginx.conf} "$tmp/"
install -m 0644 ../faoxima/platform/compat.{sh,sed} "$tmp/"
install -m 0755 ../faoxima/platform/entrypoint.sh "$tmp/platform-entrypoint.sh"
docker ps -aq --filter label=platform.managed=true | while read -r id; do
    info=$(docker inspect -f '{{.Name}} {{.Config.Image}} {{index .Config.Labels "platform.instance_slug"}} {{.State.Status}}' "$id")
    read -r name image slug status <<< "$info"
    [[ $slug =~ ^u-([a-f0-9]{20}|[a-f0-9]{8})$ && $name == "/fx-$slug" ]] || continue
    if [[ $image == botsaz/faoxima:1.4.1-0112fa6 ]]; then
        for file in compat.sed compat.sh platform-entrypoint.sh; do
            docker cp "$tmp/$file" "$id:/usr/local/bin/$file"
        done
        if [[ $status == running ]]; then
            docker exec --user www-data --workdir /var/www/faoxima "$id" sh /usr/local/bin/compat.sh </dev/null
        fi
        echo "Faoxima updated: $name ($status)"
        continue
    fi
    [[ $image == botsaz/mirza:0.9.5-212cad3 && ${#slug} == 22 ]] || continue
    docker cp "$tmp/miniapp.php" "$id:/opt/mirza/miniapp.php"
    docker cp "$tmp/nginx.conf" "$id:/opt/mirza/nginx.conf"
    docker cp "$tmp/start.sh" "$id:/opt/mirza/start.sh"
    if [[ $status == running ]]; then
        docker exec --user www-data --workdir /var/www/mirza "$id" php /opt/mirza/miniapp.php </dev/null
        docker exec "$id" sh -ec '
            sed "s|/faoxima|/$URL_PATH|g" /opt/mirza/nginx.conf >/etc/nginx/botsaz-next.conf
            nginx -t -c /etc/nginx/botsaz-next.conf
            mv /etc/nginx/botsaz-next.conf /etc/nginx/nginx.conf
            nginx -s reload
        ' </dev/null
    fi
    echo "Mini App updated: $name ($status)"
done
