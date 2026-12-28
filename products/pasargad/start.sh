#!/bin/sh
set -eu
cd /var/www/pasargad
umask 027
php /opt/pasargad/configure.php
chown root:www-data config.php
setpriv --reuid=www-data --regid=www-data --clear-groups php /opt/pasargad/migrate.php
sed "s/__SLUG__/$URL_PATH/g" /opt/pasargad/nginx.conf >/etc/nginx/nginx.conf
nginx -t
exec /usr/bin/supervisord -c /etc/supervisor/supervisord.conf
