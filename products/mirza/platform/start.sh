#!/bin/sh
set -eu
cd /var/www/mirza
echo "$URL_PATH" | grep -Eq '^u-[a-f0-9]{20}$'
ln -sfn /var/www/mirza "/var/www/$URL_PATH"
sed "s|/faoxima|/$URL_PATH|g" /opt/mirza/nginx.conf >/etc/nginx/nginx.conf
printf 'session.cookie_path=/%s/\nsession.name=MZ%s\n' "$URL_PATH" "${URL_PATH#u-}" >/usr/local/etc/php/conf.d/zz-instance.ini
nginx -t
php /opt/mirza/configure.php
test -f /opt/mirza/ready
php /opt/mirza/miniapp.php
chown -R www-data:www-data /var/www/mirza
chmod 600 config.php
echo '* * * * * cd /var/www/mirza && /usr/local/bin/php cronbot/run.php' | crontab -u www-data -
exec /usr/bin/supervisord -c /etc/supervisor/supervisord.conf
