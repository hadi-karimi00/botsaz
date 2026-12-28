#!/usr/bin/env bash
# Rebuilding the image leaves existing customer containers on their previous code.
set -euo pipefail
cd "$(dirname "$0")"
failed=0
ids=$(docker ps -aq --filter label=platform.managed=true)
for id in $ids; do
    info=$(docker inspect -f '{{.Name}} {{.Config.Image}} {{index .Config.Labels "platform.instance_slug"}} {{.State.Status}}' "$id")
    read -r name image slug status <<< "$info"
    [[ $image == botsaz/simorgh:3.4.0 && $slug =~ ^u-[a-f0-9]{20}$ && $name == "/fx-$slug" ]] || continue
    changed=0
    pending=()
    destinations=()
    while read -r previous file; do
        case "$file" in
            src/*) remote="/var/www/simorgh/${file#src/}" ;;
            platform/init.php) remote=/opt/simorgh/init.php ;;
            *) exit 1 ;;
        esac
        digest=$(docker cp "$id:$remote" - | tar -xOf - | sha256sum)
        current=$(sha256sum "$file")
        [[ ${digest%% *} != "${current%% *}" ]] || continue
        if [[ ${digest%% *} != "$previous" ]]; then
            echo "Skipping customized $name $remote" >&2
            failed=1
            continue 2
        fi
        pending+=("$file")
        destinations+=("$remote")
        changed=1
    done < previous.sha256
    # Stream mode 0644 even when upgrade.sh uses a restrictive umask.
    for i in "${!pending[@]}"; do
        file=${pending[i]}
        tar --mode=0644 --owner=0 --group=0 -C "$(dirname "$file")" -cf - "$(basename "$file")" |
            docker cp - "$id:$(dirname "${destinations[i]}")/"
    done
    if [[ $status != running ]]; then
        echo "$name is $status. Run this repair again when started."
        continue
    fi
    echo "Checking $name"
    if ! docker exec -i --user www-data -w /var/www/simorgh -e RESTORE_DEFAULT_MENU="$changed" "$id" php < repair.php; then
        failed=1
    fi
done
exit "$failed"
