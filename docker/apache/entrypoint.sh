#!/bin/sh
# Creates a self-signed certificate for login.localhost and *.login.localhost on first start (stored in the volume
# mounted to /etc/apache2/certs) and runs Apache in the foreground.
set -eu

CERTS=/etc/apache2/certs
if [ ! -f "$CERTS/cert.pem" ]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
        -subj "/CN=login.localhost" \
        -addext "subjectAltName=DNS:login.localhost,DNS:*.login.localhost" \
        -keyout "$CERTS/key.pem" -out "$CERTS/cert.pem"
    chmod 0644 "$CERTS/cert.pem"
fi

exec apache2ctl -D FOREGROUND
