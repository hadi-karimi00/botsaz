FROM php:8.4-fpm
RUN apt-get update && apt-get install -y --no-install-recommends util-linux nginx supervisor curl libcurl4-openssl-dev libonig-dev libsqlite3-dev libzip-dev libpng-dev libjpeg-dev libfreetype6-dev libicu-dev \
    && docker-php-ext-configure gd --with-jpeg --with-freetype \
    && docker-php-ext-install -j2 gd intl zip pcntl \
    && php -r 'foreach (["pdo_sqlite","curl","mbstring","openssl","sodium"] as $e) if (!extension_loaded($e)) exit(1);' \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /var/www/pasargad
ADD https://github.com/alisystemit/Pasargad-Representatives-Bot-Telegram.git#b0c20e61dfa78fd28c5a6ba49c5d3f14419f25e5 ./
COPY pasargad/*.php pasargad/dashboard.js pasargad/theme.css /opt/pasargad/
RUN chmod 755 /opt/pasargad && chmod 644 /opt/pasargad/*.php && php /opt/pasargad/ui.php && php -l /opt/pasargad/Rich.php && mkdir -p data/logs && chown -R www-data:www-data data
COPY faoxima/platform/php-pool.conf /usr/local/etc/php-fpm.d/zz-platform.conf
COPY pasargad/nginx.conf /opt/pasargad/nginx.conf
COPY pasargad/supervisor.conf /etc/supervisor/supervisord.conf
COPY pasargad/start.sh /opt/pasargad/start.sh
EXPOSE 80
ENTRYPOINT ["sh", "/opt/pasargad/start.sh"]
