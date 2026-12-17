# OpenLDAP (Debian package) for the OIDCLDAP test setup
FROM debian:trixie-slim

# Preseed the package configuration: database for dc=example,dc=org with rootdn cn=admin,dc=example,dc=org
ARG LDAP_ADMIN_PASSWORD=admin
RUN printf '%s\n' \
        "slapd slapd/no_configuration boolean false" \
        "slapd slapd/domain string example.org" \
        "slapd shared/organization string Example" \
        "slapd slapd/password1 password ${LDAP_ADMIN_PASSWORD}" \
        "slapd slapd/password2 password ${LDAP_ADMIN_PASSWORD}" \
        "slapd slapd/purge_database boolean true" \
        "slapd slapd/move_old_database boolean true" \
        | debconf-set-selections \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends slapd ldap-utils \
    && rm -rf /var/lib/apt/lists/*

COPY 03-demo-entries.ldif 04-demo-acl.ldif entrypoint.sh /docker/
RUN chmod 0755 /docker/entrypoint.sh

EXPOSE 389
CMD ["/docker/entrypoint.sh"]
