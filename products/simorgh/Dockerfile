FROM php:8.4-fpm
RUN apt-get update && apt-get install -y --no-install-recommends util-linux nginx supervisor curl libcurl4-openssl-dev libonig-dev libzip-dev libpng-dev libjpeg-dev libfreetype6-dev libicu-dev \
    && docker-php-ext-configure gd --with-jpeg --with-freetype \
    && docker-php-ext-install -j2 pdo_mysql gd intl zip \
    && php -r 'foreach (["pdo_mysql","curl","mbstring","openssl"] as $e) if (!extension_loaded($e)) exit(1);' \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /var/www/simorgh
COPY simorgh/src/ ./
COPY simorgh/platform/ /opt/simorgh/
RUN chmod -R a+rX /var/www/simorgh /opt/simorgh && mkdir storage && chown www-data:www-data storage \
    && find . /opt/simorgh -name '*.php' -exec php -l {} \; \
    && printf 'upload_max_filesize=3M\npost_max_size=4M\ndisplay_errors=Off\n' > /usr/local/etc/php/conf.d/store.ini
COPY faoxima/platform/php-pool.conf /usr/local/etc/php-fpm.d/zz-platform.conf
COPY simorgh/nginx.conf /opt/simorgh/nginx.conf
COPY simorgh/supervisor.conf /etc/supervisor/supervisord.conf
EXPOSE 80
ENTRYPOINT ["sh", "/opt/simorgh/start.sh"]
