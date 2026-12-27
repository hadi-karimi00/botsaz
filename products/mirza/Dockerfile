FROM composer:2 AS deps
WORKDIR /deps
COPY mirza/src/composer.* ./
RUN composer install --no-dev --no-plugins --no-scripts --no-interaction --prefer-dist
FROM php:8.4-fpm
RUN apt-get update && apt-get install -y --no-install-recommends nginx cron supervisor curl libzip-dev libpng-dev libjpeg-dev libfreetype6-dev libonig-dev libicu-dev libcurl4-openssl-dev libxml2-dev \
 && docker-php-ext-configure gd --with-jpeg --with-freetype \
 && docker-php-ext-install -j2 mysqli pdo_mysql zip gd mbstring intl curl soap bcmath \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /var/www/mirza
COPY mirza/src/ ./
COPY --from=deps /deps/vendor ./vendor
COPY faoxima/platform/php-pool.conf /usr/local/etc/php-fpm.d/zz-platform.conf
COPY faoxima/platform/php-faoxima.ini /usr/local/etc/php/conf.d/platform.ini
COPY faoxima/platform/supervisord.conf /etc/supervisor/supervisord.conf
COPY faoxima/platform/storage.js ./app/js/platform-storage.js
COPY mirza/platform /opt/mirza
RUN cp config.php /opt/mirza/template && cp app/index.php /opt/mirza/shell && cp index.php /opt/mirza/webhook && sed -i '/^\[program:poller\]/,/^\[program:nginx\]/{ /^\[program:nginx\]/!d; }' /etc/supervisor/supervisord.conf \
 && mkdir -p /var/log/supervisor && php -l /opt/mirza/configure.php && php -l /opt/mirza/miniapp.php && php -r 'require "vendor/autoload.php";'
ENTRYPOINT ["sh", "/opt/mirza/start.sh"]
