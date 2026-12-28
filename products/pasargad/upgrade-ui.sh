#!/usr/bin/env bash
# Copy presentation files from the fresh image without running tenant code.
set -euo pipefail
image=botsaz/pasargad:b0c20e6
base=/var/www/pasargad/assets/webapp
files=("$base/app.css" "$base/app.js" "$base/index.html" /opt/pasargad/Rich.php)
original=(
    fe174da6acde376c6f255a5d3de5ac6ebcee76fd3f4ee5992329b8c3f93f1acb
    39f6f3d842af33ef2c416e3f51a4106416c681dfaff8a0c942568037affe470d
    c996023ff13b652416ce1dd3d4dfe9af6f7250f46c75fc38af1bdf69a60c6670
    9dae5bcfab34026465f537e739070e05f3d31bc148234db3cb447e0caefd6565
)
tmp=$(mktemp -d)
cleanup() {
    if [[ -n ${source_id:-} ]]; then docker rm -v "$source_id" >/dev/null; fi
    rm -f "$tmp"/{app.css,app.js,index.html,Rich.php}
    rmdir "$tmp"
}
trap cleanup EXIT
source_id=''
ids=$(docker ps -aq --filter label=platform.managed=true)
for id in $ids; do
    info=$(docker inspect -f '{{.Name}} {{.Config.Image}} {{index .Config.Labels "platform.instance_slug"}}' "$id")
    read -r name tag slug <<< "$info"
    [[ $tag == "$image" && $slug =~ ^u-([a-f0-9]{20}|[a-f0-9]{8})$ && $name == "/fx-$slug" ]] || continue
    if [[ -z $source_id ]]; then
        source_id=$(docker create --network none "$image")
        for file in "${files[@]}"; do
            dest="$tmp/${file##*/}"
            docker cp "$source_id:$file" - | tar -xOf - > "$dest"
            test -s "$dest"
            chmod 0644 "$dest"
        done
    fi
    pending=()
    for i in "${!files[@]}"; do
        file=${files[i]}
        digest=$(docker cp "$id:$file" - | tar -xOf - | sha256sum)
        current=$(sha256sum "$tmp/${file##*/}")
        [[ ${digest%% *} != "${current%% *}" ]] || continue
        if [[ ${digest%% *} != "${original[i]}" ]]; then
            echo "Skipping $name (custom $file)" >&2
            continue 2
        fi
        pending+=("$file")
    done
    for file in "${pending[@]}"; do
        docker cp "$tmp/${file##*/}" "$id:$file"
        echo "Updated $name $file"
    done
done
