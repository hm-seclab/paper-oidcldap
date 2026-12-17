# OIDCLDAP

OpenID Connect authentication for web applications that only support LDAP authentication.

Many web applications still only support LDAP-based authentication and thus cannot benefit from centrally enforced
authentication policies such as multi-factor authentication or passkeys at an OpenID Connect (OIDC) identity provider.
OIDCLDAP bridges this gap without modifying the applications: after a successful OIDC login it provisions an
ephemeral user with a random password in a dedicated LDAP directory and logs the user in to the application
automatically. The application keeps authenticating against LDAP; the user only ever sees the OIDC login.

The approach is described in the accompanying paper, see [README.md](README.md).

OIDCLDAP is meant as a transitional solution. Wherever an application supports OIDC or SAML natively, integrate it
directly with the identity provider instead.

## How it works

```
Browser ──HTTPS──> Apache (OIDC relying party, reverse proxy) ──> OIDCLDAP service ──> LDAP-only application
                        │                                              │                        │
                        └── OIDC ──> Identity provider (e.g. Shibboleth IdP + eduMFA)          │
                                                                       └── LDAP ──> OIDCLDAP directory <── LDAP bind
```

1. The user opens an application via its proxy host, e.g. `https://glpi.login.example.org/`.
2. Without a login token, OIDCLDAP redirects to `https://login.example.org/services/glpi`, which Apache redirects to
   `https://login.example.org/oidcldap/glpi`. This path is protected by
   [mod_auth_openidc](https://github.com/OpenIDC/mod_auth_openidc), which performs the OIDC login at the identity
   provider, where all authentication policies (MFA, passkeys, ...) are enforced, and proxied to OIDCLDAP.
3. Apache passes the claims (`preferred_username`, `name`, `given_name`, `family_name`, `email`) as request headers to
   OIDCLDAP.
4. OIDCLDAP creates or updates the user `uid=<preferred_username>,ou=glpi,<base>` in the OIDCLDAP directory and sets a
   new random password (16 characters, CSPRNG) on every login.
5. OIDCLDAP redirects the browser back to the application with a one-time login token. The token is valid for
   60 seconds, can be used only once and only by the browser that went through the OIDC login (bound by a cookie).
6. When the browser requests the login page with the token, OIDCLDAP fetches the page from the application and injects
   the credentials: either as pre-filled form values or by a small script that fills in and submits the login form
   once it has been rendered (comparable to a password manager). Alternatively, OIDCLDAP serves a helper page that
   fetches the login page in the browser, fills it in and submits it (used for GLPI).
7. The application verifies the credentials by an ordinary LDAP bind against the OIDCLDAP directory and establishes its
   own session. All further requests go directly from Apache to the application.

A housekeeping job deletes users that have not logged in for a configurable time, which bounds the lifetime of the
ephemeral passwords.

Each application uses its own OU and its own read-only bind account, so applications cannot see each other's users.
The institution-wide production directory is neither used nor modified.

## Requirements

- Python 3.9 or newer
- Apache 2.4 with mod_ssl, mod_headers, mod_rewrite, mod_proxy, mod_proxy_http and mod_auth_openidc
- An LDAP server for the ephemeral users, e.g. OpenLDAP (schemas core, cosine, inetorgperson)
- An OIDC provider, e.g. the Shibboleth IdP with the OIDC OP plugin, releasing at least `preferred_username`
  (`name`, `given_name`, `family_name` and `email` are optional; see [Identity provider](#identity-provider))
- DNS names for the login host (`login.example.org`) and one name per service below it (`<service>.login.example.org`),
  e.g. by a wildcard record, and matching TLS certificates

## Installation

```bash
useradd --system --home-dir /opt/oidcldap --shell /usr/sbin/nologin oidcldap
git clone <repository-url> /opt/oidcldap
python3 -m venv /opt/oidcldap/venv
/opt/oidcldap/venv/bin/pip install -r /opt/oidcldap/requirements.txt
install -d -m 0750 -g oidcldap /etc/oidcldap
install -m 0640 -g oidcldap /opt/oidcldap/examples/config.yaml /etc/oidcldap/config.yaml
install -m 0644 /opt/oidcldap/examples/systemd/oidcldap.service /etc/systemd/system/
```

Then set up the directory, the reverse proxy and the applications as described below, adapt
`/etc/oidcldap/config.yaml` and start the service:

```bash
systemctl daemon-reload
systemctl enable --now oidcldap
```

The service reads its configuration from `/etc/oidcldap/config.yaml` and logs to stdout (journald with the example
unit). Unhandled exceptions are additionally written to `/var/log/oidcldap/exceptions.log`. For testing, it can be
started in the foreground with `python3 src/oidcldap.py --loglevel debug` (see the warning on debug logging below).

## Configuration

All configuration items are documented with their defaults in [examples/config.yaml](examples/config.yaml). The most
important ones:

| Item | Meaning |
|---|---|
| `webserver.login_host` | Host serving `/services/<service>` and `/oidcldap/<service>`; services are served as `<service>.<login_host>` (required) |
| `webserver.services` | The protected applications: name, `type` and `upstream` URL (required, see below) |
| `webserver.socket_host`, `webserver.socket_port` | Listen address of the service, default `127.0.0.1:8080` |
| `webserver.token_lifetime` | Validity of login tokens in seconds, default 60 |
| `ldap.server_uri`, `ldap.base` | OIDCLDAP directory and base below which users are managed (`ldap.base` is required) |
| `ldap.bind_dn`, `ldap.bind_pwd` | Account of the service with write access below the base |
| `housekeeping.max_age` | Hours after the last login after which a user is deleted, default 24 |
| `housekeeping.check_interval` | Minutes between housekeeping runs, default 5 |

The configuration is validated at startup; the service refuses to start with an explanatory error message if required
items are missing or malformed.

## Identity provider

OIDCLDAP needs to be registered as a single OIDC client (relying party) at the identity provider, regardless of the
number of protected applications. The identity provider has to provide:

- **Client registration:** a confidential client using the authorization code flow, with the redirect URI
  `https://login.example.org/redirect_uri` (must match `OIDCRedirectURI`) and a token endpoint authentication method
  matching mod_auth_openidc (`client_secret_basic` by default, otherwise set `OIDCProviderTokenEndpointAuth`).
- **Scopes:** `openid profile email`, as requested via `OIDCScope`.
- **Claims:** `preferred_username` is required. It becomes the LDAP `uid` and thus the login name within the
  applications, so it should be unique and stable, e.g. the institutional account name. `name`, `given_name`,
  `family_name` and `email` are optional and become `displayName`, `givenName`, `sn` and `mail`. mod_auth_openidc
  takes the claims from the ID token and the userinfo endpoint.
- **Authentication strength:** MFA and passkeys are enforced by the authentication flows of the identity provider
  (e.g. using eduMFA). To let the reverse proxy verify the authentication strength, the identity provider has to
  return a corresponding `acr` value (e.g. `https://refeds.org/profile/mfa`); mod_auth_openidc can request it via
  `OIDCAuthRequestParams acr_values=...` and enforce it with `Require claim acr:...`.

### Shibboleth IdP

With the Shibboleth IdP and its OIDC OP plugin, this translates to the following steps. They are given as orientation
and have not been tested with this repository; refer to the plugin documentation for your IdP version.

- Register the client, e.g. statically with client metadata in JSON loaded by a client information resolver:

  ```json
  {
    "client_id": "login.example.org",
    "client_secret": "change-me",
    "redirect_uris": ["https://login.example.org/redirect_uri"],
    "response_types": ["code"],
    "grant_types": ["authorization_code"],
    "scope": "openid profile email",
    "token_endpoint_auth_method": "client_secret_basic"
  }
  ```

- Enable the OIDC SSO profile (`OIDC.SSO`) for the client in the relying party configuration.
- Make sure that the source attributes are mapped to the claim names above (transcoding rules with the property
  `oidc.name`), e.g. the account name to `preferred_username`.
- Release the attributes to the client in the attribute filter. OIDC clients are identified by their client ID; the
  attribute IDs depend on your attribute resolver:

  ```xml
  <AttributeFilterPolicy id="login.example.org">
      <PolicyRequirementRule xsi:type="Requester" value="login.example.org" />
      <AttributeRule attributeID="uid" permitAny="true" />
      <AttributeRule attributeID="displayName" permitAny="true" />
      <AttributeRule attributeID="givenName" permitAny="true" />
      <AttributeRule attributeID="sn" permitAny="true" />
      <AttributeRule attributeID="mail" permitAny="true" />
  </AttributeFilterPolicy>
  ```

- Enforce MFA for the client in the authentication configuration (e.g. eduMFA as second factor or passkeys) and, if
  the proxy shall verify it, map the MFA flow to an `acr` value such as `https://refeds.org/profile/mfa`.

## Directory

[examples/openldap/](examples/openldap/) contains LDIF files for OpenLDAP:

- [01-entries.ldif](examples/openldap/01-entries.ldif) creates the base, the service account of OIDCLDAP, one OU per
  service and one bind account per application. The OUs must exist before the first login; OIDCLDAP does not create
  them. Accounts must not be `person` entries inside the service OUs, since the housekeeping deletes such entries.
- [02-acl.ldif](examples/openldap/02-acl.ldif) restricts access: OIDCLDAP may write below the base, each application
  may only read the users of its own OU (never the password hashes), and anonymous users may only authenticate.

Users are created with the object classes `inetOrgPerson` and `simpleSecurityObject` and the attributes `uid`, `cn`
(both the username), `sn` (family name, or the username if not available), `displayName`, `givenName`, `mail` and
`userPassword` (salted SHA hash).

If the applications run on other hosts than the directory, enable TLS (`ldaps://` or StartTLS) on the LDAP server.

## Reverse proxy

[examples/apache/oidcldap.conf](examples/apache/oidcldap.conf) is a complete example for Apache with mod_auth_openidc.
Points to observe:

- OIDCLDAP trusts the claim request headers. Only Apache may be able to reach the service (default listen address
  `127.0.0.1`; use a firewall if Apache runs on another host). mod_auth_openidc passes the claims as `OIDC_CLAIM_*`
  headers and removes headers with this prefix sent by the client (`OIDCScrubRequestHeaders`, enabled by default;
  do not disable it).
- Set `ProxyPreserveHost On` only for the requests passed to OIDCLDAP, which selects the service by the `Host`
  header (requests for other hosts are rejected with 404). Requests passed directly to an application should keep the
  application's own host name, as some applications (e.g. GLPI) do not work with the host name of the proxy.
- OIDCLDAP sends the browser to `/services/<service>` to log in, which a `RewriteRule` at virtual host level
  redirects to `/oidcldap/<service>`. In production, this detour avoided sporadic "Bad Request" errors of the OIDC
  login, while a variant performing the OIDC login within a Location `/services/` and redirecting afterwards did not.
  The cause of the errors is not known.
- OIDCLDAP is registered as a single OIDC client at the identity provider, regardless of the number of services. To
  require a certain authentication strength, use a claim requirement such as
  `Require claim acr:https://refeds.org/profile/mfa` instead of `Require valid-user`.
- Per service, only the login-related paths (see the service types below) are routed to OIDCLDAP; everything else
  goes directly to the application.
- The applications should only be reachable through the proxy. Then the reverse proxy requiring OIDC login becomes
  a line of defense.

## Applications

Configure each application to authenticate against the OIDCLDAP directory:

| Setting | Value (example for GLPI) |
|---|---|
| LDAP server | the OIDCLDAP directory |
| Bind DN / password | `cn=glpi,ou=oidcldap,dc=example,dc=org` (from 01-entries.ldif) |
| Search base | `ou=glpi,ou=oidcldap,dc=example,dc=org` |
| Login attribute / filter | `uid`, e.g. `(uid=%s)` |
| Attributes | `mail`, `displayName`, `givenName`, `sn` |

In addition, configure the public URL of the application to `https://<service>.<login_host>/` (e.g. GLPI "URL of the
application", Grafana `root_url`), so that links and redirects generated by the application lead to the proxy. As
Apache does not preserve the `Host` header for the requests passed directly to the application, applications that
compare the `Origin` header of write requests with the `Host` header need the public host name as trusted origin
(Grafana: `[security] csrf_trusted_origins = grafana.login.example.org`).

OIDCLDAP fetches login pages from the `upstream` URL with certificate verification. If the applications use
certificates of an internal CA, point the environment variable `REQUESTS_CA_BUNDLE` of the service to the CA bundle
(e.g. `Environment=REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt` in the systemd unit).

### Service types

The login mediation for an application is described by its service type (`SERVICE_TYPES` in
[src/modules/cherrypy.py](src/modules/cherrypy.py)):

| Type | Login mediation | Paths routed to OIDCLDAP |
|---|---|---|
| `glpi` | serves the helper page `/helper.html`, which fetches the login page via `/index_.php` (a second name for GLPI's `index.php` in Apache), fills it in, selects the authentication source `ldap-2` and submits it; adapt `replacements` to the id of the OIDCLDAP directory in your GLPI | `/`, `/index.php` (logout), `/helper.html` (entry path) |
| `grafana` | fills in and submits the form of `/login` by script; clears `grafana_session` on logout | `/login`, `/logout` |
| `savapage` | fills in and submits the form of `/user` by script | `/` (proxied to `/user`) |
| `generic` | fills in and submits the form of `/` by script; selectors must be configured | `/` |

Every setting of a type can be overridden per service, which allows integrating further applications with an ordinary
login form by configuration only:

```yaml
webserver:
  services:
    wiki:
      type: generic
      upstream: https://wiki.example.org
      entry_path: /login                # where the browser is sent with the login token
      login_paths: [/login]             # requested without token: start the OIDC login
      inject_path: /login               # upstream page that gets the credentials injected
      logout_paths: [/logout]           # requested without token: back to the login host
      logout_cookies: [wiki_session]    # application cookies cleared on logout
      selectors:                        # CSS selectors of the login form
        user: 'input[name="username"]'
        password: 'input[name="password"]'
        button: 'button[type="submit"]'
```

Further settings are `path_map` (request paths proxied to a different upstream path), `inject` (`script`, `prefill`
or `replace`), `prefill_ids` (ids of the username and password field for `prefill`), and for `replace`
`serve_paths` (paths of the helper page), `fetch_path` (page fetched by the helper page) and `replacements` (string
replacements applied to the fetched page; `%(username)s` and `%(password)s` are replaced by the quoted, HTML-escaped
value, e.g. `value=%(username)s`). Remember to route the configured paths to OIDCLDAP in the Apache configuration, and
to add an OU, a bind account and an access rule for the new service to the directory.

## Operation and security notes

- Credentials, tokens and LDAP attribute values are not logged by OIDCLDAP. **Do not run the service with
  `--loglevel debug` in production:** at debug level the LooselyCoupled framework logs the arguments of internal
  tasks, which include the generated passwords.
- The lifetime of the ephemeral passwords is bounded by `housekeeping.max_age` plus `housekeeping.check_interval`.
  Choose it in line with the session lifetime at the identity provider. Every login sets a new password. Application
  sessions established before may outlive the password, according to the application's own session policy.
- Login tokens are kept in memory. Restarting the service only invalidates logins that are in progress at that moment.
- During the automated login the credentials are transiently present in the browser (as with any form-based login),
  and the injected login pages are served with caching disabled.
- The LooselyCoupled framework serves a Prometheus metrics endpoint on port 9090 (`prometheus.port`) on all
  interfaces. Restrict access to it with a firewall.
- Apache and OIDCLDAP are part of the trusted authentication infrastructure: keep them patched, restrict
  administrative access and prevent direct access to the applications.

## Test setup

[docker/](docker/) contains a self-contained test setup of all components (Keycloak as identity provider, Apache
with mod_auth_openidc, OpenLDAP initialized with the example configuration, OIDCLDAP, Grafana and a minimal demo
application) together with automated end-to-end and browser tests. See [docker/README.md](docker/README.md).

## Limitations

- Only users who have logged in recently exist in the OIDCLDAP directory. Application features that rely on searching
  the directory for other users (e.g. inviting users) are therefore limited.
- The automated login depends on the structure of the application's login page and may need adaptation after
  application updates.
- OIDCLDAP runs as a single process and handles the LDAP operations synchronously.

## License

AGPL 3 licensed, see [LICENSE](LICENSE).
