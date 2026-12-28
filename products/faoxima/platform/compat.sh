#!/bin/sh
# Target the known upstream expressions, leaving already migrated files untouched.
set -eu
rules="$(dirname "$0")/compat.sed"
patch_file() {
    [ -f "$1" ] && [ ! -L "$1" ] || exit 1
    if grep -Fq "$2" "$1"; then
        sed -i -f "$rules" "$1"
        php -l "$1" >/dev/null
    fi
}
for file in vpnbot/*/index.php; do
    patch_file "$file" '$Pathfiles = rtrim'
done
