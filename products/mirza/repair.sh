#!/usr/bin/env bash
# Existing customer containers keep their original image when Compose is upgraded.
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -f "$tmp/pool.conf" "$tmp/original.php" "$tmp/compat.sh" "$tmp/compat.sed" "$tmp/platform-entrypoint.sh" "$tmp/nginx.conf" "$tmp/start.sh" "$tmp/miniapp.php"; rmdir "$tmp"' EXIT
install -m 0644 platform/{start.sh,miniapp.php,nginx.conf} "$tmp/"
install -m 0644 ../faoxima/platform/compat.{sh,sed} "$tmp/"
install -m 0755 ../faoxima/platform/entrypoint.sh "$tmp/platform-entrypoint.sh"
# Restore only byte-for-byte matches of the patches shipped in f31b719.
# Never touch tenant configuration, database records or locally edited code.
restore_original() {
    local product=$1 file=$2 legacy=$3 remote digest
    remote="$id:/var/www/$product/$file"
    digest=$(docker cp "$remote" - | tar -xOf - | sha256sum)
    if [[ ${digest%% *} == "$legacy" ]]; then
        install -m 0644 "../$product/src/$file" "$tmp/original.php"
        docker cp "$tmp/original.php" "$remote"
        echo "Restored upstream $file for $name"
    fi
}

# Existing bots keep their old peak concurrency and container limits. Only
# replace the exact factory pool, without interrupting an active request.
update_pool() {
    local remote="$id:/usr/local/etc/php-fpm.d/zz-platform.conf" digest
    digest=$(docker cp "$remote" - | tar -xOf - | sha256sum) || return 0
    if [[ ${digest%% *} == 218dae2c551536598515510de5f83f9c36384efbd8f3b0d8e6c3a1f6a4b5635d ]]; then
        sed 's/^pm.max_children = 4$/pm.max_children = 20/' ../faoxima/platform/php-pool.conf > "$tmp/pool.conf"
        chmod 644 "$tmp/pool.conf"
        docker cp "$tmp/pool.conf" "$remote"
        echo "On-demand PHP workers enabled at next start: $name"
    fi
}

docker ps -aq --filter label=platform.managed=true | while read -r id; do
    info=$(docker inspect -f '{{.Name}} {{.Config.Image}} {{index .Config.Labels "platform.instance_slug"}} {{.State.Status}}' "$id")
    read -r name image slug status <<< "$info"
    [[ $slug =~ ^u-([a-f0-9]{20}|[a-f0-9]{8})$ && $name == "/fx-$slug" ]] || continue
    if [[ $image == botsaz/faoxima:1.4.1-0112fa6 ]]; then
        update_pool
        restore_original faoxima src/Api/Handlers/UserInfoHandler.php 2954fd89a2fb18a1bc005e309cbff22a1ec4229c869347938c47fbd13e4b4d1f
        restore_original faoxima src/Admin/Web/Pages/ReportsRequestHelpers.php 0f1f9b02bb7ea1197112ddc3e1cacdc05b6c285650e95a91be7fd1c9c738e09f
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
    update_pool
    restore_original mirza cronbot/alert_balance.php 6fc70e4ca85226c06328e463da5446c39f94ea5ccd02e04fae02c2929261b7db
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
