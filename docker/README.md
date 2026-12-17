# Docker test setup

This directory contains a self-contained setup of all components of OIDCLDAP for testing and demonstration. It uses
the example configurations of the repository where possible (the LDAP directory is initialized with
[examples/openldap/](../examples/openldap/) verbatim) and includes automated end-to-end and browser tests.

**For testing only.** All passwords and secrets are test values, and the setup uses a self-signed certificate.

## Components

| Service | Purpose |
|---|---|
| `keycloak` | OIDC identity provider (Keycloak) with the client `oidcldap`, the test users `alice`/`alice` and `joerg`/`joerg`, and passkeys enabled |
| `apache` | Reverse proxy with mod_auth_openidc, serving `https://login.localhost` and `https://<service>.login.localhost` |
| `oidcldap` | The OIDCLDAP service, built from this repository |
| `ldap` | OpenLDAP with the entries and access rules of `examples/openldap/` plus the additional service `demo` |
| `grafana` | LDAP-only application 1: Grafana, a single-page application (`type: grafana`, script injection) |
| `demoapp` | LDAP-only application 2: minimal application with a classic login form (`type: generic` with `inject: prefill` and `path_map`) |
| `e2e` | End-to-end test over HTTPS (profile `test`) |
| `browser-test` | Browser test with Chromium, executing the injected login script (profile `browser`) |

## Requirements

- Docker with Docker Compose 2.20 or newer
- Free ports 80 and 443 (Apache) and 8080 (Keycloak) on the local host
- A browser that resolves `*.localhost` to the local host (Chrome, Edge and Firefox do). Otherwise add
  `login.localhost`, `grafana.login.localhost`, `demo.login.localhost` and `keycloak.localhost` with `127.0.0.1` to
  `/etc/hosts`.

## Usage

```bash
cd docker
docker compose up -d --build
```

Keycloak needs about half a minute to start. Then open <https://login.localhost/> and accept the warning about the
self-signed certificate for `login.localhost`, `grafana.login.localhost` and `demo.login.localhost`. Alternatively,
copy the certificate with `docker compose cp apache:/etc/apache2/certs/cert.pem .` and add it to the trusted
certificates of your system or browser.

| URL | Description |
|---|---|
| <https://login.localhost/> | Landing page with links to the applications |
| <https://grafana.login.localhost/login> | Grafana: OIDC login, then automated login by the injected script |
| <https://demo.login.localhost/> | Demo application: OIDC login, then a pre-filled login form |
| <http://keycloak.localhost:8080/admin/> | Keycloak administration (`admin`/`admin`) |

Useful commands:

```bash
docker compose logs -f oidcldap apache    # follow the logs
docker compose exec ldap ldapsearch -x -D uid=oidcldap,ou=oidcldap,dc=example,dc=org -w oidcldap-test \
    -b ou=oidcldap,dc=example,dc=org '(objectClass=person)'   # list the ephemeral users
docker compose down -v                    # stop and remove everything (incl. directory content and certificate)
```

The housekeeping is configured with a short lifetime: ephemeral users are deleted about one to two minutes after
their last login (see [oidcldap/config.yaml](oidcldap/config.yaml)).

## Passkeys

To demonstrate that OIDCLDAP gives LDAP-only applications access to modern authentication methods, the Keycloak
realm has passkeys enabled (*Authentication → Policies → Webauthn Passwordless Policy → Enable Passkeys*). The
standard login form then offers registered passkeys directly in the username field (conditional mediation, i.e.
autofill) and via a passkey button; the password login remains available, which the automated tests rely on.

Use Chrome or Edge, which treat `http://keycloak.localhost` as a secure context as required by WebAuthn. To try it
without a hardware authenticator or Touch ID, open the Chrome DevTools on the Keycloak page, select *More tools →
WebAuthn*, enable the virtual authenticator environment and add an authenticator (protocol `ctap2`, transport
`internal`, with resident keys and user verification); keep the DevTools open while registering and using it.

1. Register a passkey: open <http://keycloak.localhost:8080/realms/oidcldap/account>, log in as `alice`/`alice`, go
   to *Account security → Signing in* and set up a passkey. (Alternatively, add the required action *Webauthn
   Register Passwordless* to the user in the admin console; Keycloak then asks for a passkey at the next login.)
2. Discard the existing sessions, e.g. delete the site data of `login.localhost`, `grafana.login.localhost`,
   `demo.login.localhost` and `keycloak.localhost` in the browser settings.
3. Open <https://grafana.login.localhost/login>, click into the username field of the Keycloak login form and select
   the passkey. After the passkey verification, the injected script logs in to Grafana without further interaction;
   the demo application is then accessible via single sign-on.

Grafana and the demo application still verify an ephemeral LDAP password only; the passkey is seen by the identity
provider exclusively. The reverse proxy of the test setup does not enforce a particular authentication method
(no `acr` check). `docker compose down -v` removes the registered passkeys from Keycloak; also delete the passkey
entry for `keycloak.localhost` in your browser or password manager then.

## Tests

With the setup running:

```bash
docker compose --profile test run --rm e2e                   # end-to-end test (a few seconds)
docker compose --profile test run --rm e2e --housekeeping    # additionally waits for the housekeeping (up to 5 minutes)
docker compose --profile browser run --rm browser-test       # browser test with Chromium
```

The end-to-end test runs the complete flow like a browser, without executing JavaScript, and checks among others:

- OIDC login at the identity provider, provisioning and the redirect with a one-time login token (no credentials in
  the URL), and injected pages not being cached
- credential injection (pre-filled form, injected script with escaped values) and the login to both applications via
  LDAP with the ephemeral credentials; UTF-8 claims (`Jörg Müller`)
- real LDAP binds against the directory: ephemeral password valid, wrong password rejected, password rotated on the
  next login; access control (application accounts see only their own OU and no password hashes, no anonymous search)
- rejection of a used login token and of a login token opened in another browser (login CSRF)
- cookies and redirects of the applications passed on unchanged, logout handling
- optionally the deletion of ephemeral users by the housekeeping, while accounts and OUs remain

The browser test performs the logins in Chromium: the injected script logs in to Grafana without user interaction,
the demo application shows the pre-filled form, and the logout leads back to the login host.

Not covered by the setup: the service types `glpi` and `savapage` (no application containers), enforcement of an
authentication strength (`acr`) at the proxy, TLS between the components, and automated tests of the passkey login
(see [Passkeys](#passkeys) for a manual test).

## Using another identity provider

The identity provider is selected by the variable `IDP` (default: `keycloak`), which refers to the directory
`idp/<IDP>/`. To add another identity provider, e.g. a Shibboleth IdP with the OIDC OP plugin:

1. Create `idp/<name>/compose.yaml` with the service(s) of the identity provider. Its endpoints have to be reachable
   from the browser (publish the port, use a `*.localhost` host name) and from the `apache` container (back-channel:
   metadata, token, userinfo and keys; note that libcurl resolves `*.localhost` always to `127.0.0.1`, so use the
   container name for the back-channel, see `idp/keycloak/compose.yaml`).
2. Create `idp/<name>/oidc.env` with `OIDC_PROVIDER_METADATA_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`,
   `OIDC_SCOPE` and `OIDC_TOKEN_ENDPOINT_AUTH`.
3. Register the client with the redirect URI `https://login.localhost/redirect_uri` and release the claims
   `preferred_username`, `name`, `given_name`, `family_name` and `email` (see
   [Identity provider](../DOCUMENTATION.md#identity-provider)). The tests log in with the users `alice`/`alice` and
   `joerg`/`joerg` (display name `Jörg Müller`); `e2e.py` and `browser_test.py` currently fill in the Keycloak login
   form and need to be extended for the login form of the new identity provider.
4. Start with `IDP=<name> docker compose up -d --build`.
