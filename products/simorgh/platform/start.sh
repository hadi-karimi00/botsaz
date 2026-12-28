#!/bin/sh
set -eu
cd /var/www/simorgh
umask 027
php /opt/simorgh/configure.php
chown root:www-data config.php installed.lock
chmod 640 config.php installed.lock
setpriv --reuid=www-data --regid=www-data --clear-groups php /opt/simorgh/init.php
sed "s/__SLUG__/$URL_PATH/g" /opt/simorgh/nginx.conf >/etc/nginx/nginx.conf
nginx -t
exec /usr/bin/supervisord -c /etc/supervisor/supervisord.conf
