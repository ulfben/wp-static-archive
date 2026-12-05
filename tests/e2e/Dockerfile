FROM wordpress:cli-2.12.0-php8.3 AS cli
FROM wordpress:6.9.4-php8.3-fpm

RUN apt-get update && apt-get install -y --no-install-recommends \
    apache2-utils curl mariadb-client nginx procps python3 rsync wget \
    && rm -rf /var/lib/apt/lists/*
COPY --from=cli /usr/local/bin/wp /usr/local/bin/wp
