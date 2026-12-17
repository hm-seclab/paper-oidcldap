#!/bin/bash
# Starts slapd and, on first start, loads the example entries and access rules from examples/openldap/ (mounted
# to /docker/examples) as well as the entries and access rule of the demo service.
set -euo pipefail

MARKER=/var/lib/ldap/.oidcldap-initialized
ADMIN_DN=cn=admin,dc=example,dc=org

install -d -o openldap -g openldap /run/slapd
slapd -h "ldap:/// ldapi:///" -u openldap -g openldap -F /etc/ldap/slapd.d -d 256 &
SLAPD_PID=$!

for _ in $(seq 1 30); do
    ldapsearch -Q -LLL -Y EXTERNAL -H ldapi:/// -b cn=config -s base dn >/dev/null 2>&1 && break
    sleep 1
done

# Replace the password placeholders by hashes of the passwords given in the environment, based on the RDN of the
# entry the placeholder belongs to
fill_passwords() {
    awk -v h_oidcldap="$(slappasswd -s "$LDAP_OIDCLDAP_PASSWORD")" \
        -v h_glpi="$(slappasswd -s "$LDAP_GLPI_PASSWORD")" \
        -v h_grafana="$(slappasswd -s "$LDAP_GRAFANA_PASSWORD")" \
        -v h_print="$(slappasswd -s "$LDAP_PRINT_PASSWORD")" \
        -v h_demo="$(slappasswd -s "$LDAP_DEMO_PASSWORD")" '
        /^dn: / { split(substr($0, 5), parts, ","); rdn = parts[1] }
        /REPLACE-WITH-SLAPPASSWD-OUTPUT/ {
            if (rdn == "uid=oidcldap") h = h_oidcldap
            else if (rdn == "cn=glpi") h = h_glpi
            else if (rdn == "cn=grafana") h = h_grafana
            else if (rdn == "cn=print") h = h_print
            else if (rdn == "cn=demo") h = h_demo
            else { print "No password for " rdn > "/dev/stderr"; exit 1 }
            print "userPassword: " h
            next
        }
        { print }' "$1"
}

if [ ! -f "$MARKER" ]; then
    echo "Initializing directory from examples/openldap/ ..."
    fill_passwords /docker/examples/01-entries.ldif | ldapadd -x -H ldapi:/// -D "$ADMIN_DN" -w "$LDAP_ADMIN_PASSWORD"
    ldapmodify -Q -Y EXTERNAL -H ldapi:/// -f /docker/examples/02-acl.ldif
    echo "Adding demo service ..."
    fill_passwords /docker/03-demo-entries.ldif | ldapadd -x -H ldapi:/// -D "$ADMIN_DN" -w "$LDAP_ADMIN_PASSWORD"
    ldapmodify -Q -Y EXTERNAL -H ldapi:/// -f /docker/04-demo-acl.ldif
    touch "$MARKER"
    echo "Directory initialized"
fi

wait "$SLAPD_PID"
