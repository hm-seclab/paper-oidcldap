# OIDCLDAP: Bridging LDAP-Only Web Applications with OpenID Connect Authentication

This repository accompanies the paper _OIDCLDAP: Bridging LDAP-Only Web Applications with OpenID Connect
Authentication_, accepted to the 34. DFN-Konferenz "Sicherheit in vernetzten Systemen" (Hamburg, February 2027).

Many web applications in active use still support only LDAP-based authentication. They cannot benefit from the
centrally enforced authentication policies of a modern OpenID Connect (OIDC) identity provider, such as multi-factor
authentication or passkeys. OIDCLDAP bridges this gap without modifying the applications: after a successful OIDC
login, it provisions an ephemeral user with a random password in a dedicated LDAP directory and logs the user in to
the application automatically. The application keeps authenticating against LDAP, while the user only ever sees the
OIDC login.

OIDCLDAP is in production use at our institution for several services (GLPI, Grafana and SavaPage). It is meant as a
transitional solution: wherever an application supports OIDC or SAML natively, integrate it directly with the
identity provider instead.

## Contents

| Path | Content |
|---|---|
| [src/](src/) | The OIDCLDAP service (Python, CherryPy and ldap3): user provisioning, login mediation and housekeeping |
| [examples/](examples/) | Example configurations for OIDCLDAP, Apache with mod_auth_openidc, OpenLDAP and systemd |
| [docker/](docker/) | Self-contained test setup (Keycloak, Apache, OpenLDAP, Grafana and a demo application) with automated end-to-end and browser tests |
| [DOCUMENTATION.md](DOCUMENTATION.md) | Architecture, installation, configuration and operation |

To try OIDCLDAP locally, start the test setup as described in [docker/README.md](docker/README.md).

## Authors

[Dirk Henrici](mailto:dirk.henrici@hm.edu)

Erwin Kupris

Andrea Maurer

Thomas Schreck

## Citation

```bibtex
@inproceedings{henrici2027oidcldap,
  author    = {Henrici, Dirk and Kupris, Erwin and Maurer, Andrea and Schreck, Thomas},
  title     = {{OIDCLDAP}: Bridging {LDAP}-Only Web Applications with {OpenID} Connect Authentication},
  booktitle = {34. DFN-Konferenz "Sicherheit in vernetzten Systemen"},
  address   = {Hamburg, Germany},
  year      = {2027},
  month     = feb,
}
```

## License

AGPL-3.0, see [LICENSE](LICENSE).
