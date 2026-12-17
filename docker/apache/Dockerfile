# Apache reverse proxy with mod_auth_openidc for the OIDCLDAP test setup
FROM debian:trixie-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        apache2 libapache2-mod-auth-openidc openssl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && a2enmod ssl headers alias rewrite proxy proxy_http auth_openidc \
    && a2dissite 000-default \
    && install -d /etc/apache2/certs

COPY oidcldap.conf /etc/apache2/sites-available/oidcldap.conf
COPY htdocs/ /var/www/oidcldap/
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh && a2ensite oidcldap

EXPOSE 80 443
CMD ["/entrypoint.sh"]
