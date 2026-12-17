"""End-to-end test of the OIDCLDAP test setup.

Runs the complete flow over HTTPS against Apache like a browser would (without executing JavaScript): OIDC login at
the identity provider, provisioning, login token handover, credential injection and the login to the applications.
The LDAP checks use real binds against the directory. Run with:

    docker compose --profile test run --rm e2e [--housekeeping]
"""

import html
import json
import os
import re
import sys
import time
import urllib.parse

import ldap3
import requests

LDAP_URI = os.environ['LDAP_URI']
BASE = os.environ['LDAP_BASE']
USERS = {'alice': 'alice', 'joerg': 'joerg'}
failures = []


def check(condition, message):
    print(('  ok    ' if condition else '  FAIL  ') + message)
    if not condition:
        failures.append(message)
    return condition


def wait_for(url, timeout=180):
    """Wait until the URL answers (identity provider and applications may still be starting)"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if requests.get(url, timeout=5, allow_redirects=False).status_code < 500:
                return
        except requests.RequestException:
            pass
        time.sleep(2)
    sys.exit(f'Timeout waiting for {url}')


def follow(session, method, url, stop=None, **kwargs):
    """Request url and follow redirects; returns the final response, or the redirect target if stop(target) is true"""
    while True:
        r = session.request(method, url, allow_redirects=False, **kwargs)
        if r.status_code not in (301, 302, 303, 307, 308):
            return r
        url = urllib.parse.urljoin(url, r.headers['Location'])
        if stop and stop(url):
            return url
        method, kwargs = 'GET', dict()


def oidc_login(session, url, username, stop=None):
    """Open url, log in at the identity provider if asked to and return the final response (see follow())"""
    r = follow(session, 'GET', url, stop)
    if isinstance(r, str):
        return r
    form = re.search(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', r.text)
    if form:  # login form of the identity provider (Keycloak)
        # Keycloak (served via http in the test setup) sets its cookies with the Secure flag. Browsers accept this
        # for http://*.localhost (potentially trustworthy origin), the Python cookie jar does not send them
        for cookie in session.cookies:
            if cookie.domain.endswith('keycloak.localhost'):
                cookie.secure = False
        r = follow(session, 'POST', html.unescape(form.group(1)), stop,
                   data={'username': username, 'password': USERS[username]})
    return r


def ldap_bind(dn, password):
    conn = ldap3.Connection(ldap3.Server(LDAP_URI), dn, password)
    ok = conn.bind()
    conn.unbind()
    return ok


def ldap_search(dn, password, base, flt='(objectClass=*)', attributes=None):
    conn = ldap3.Connection(ldap3.Server(LDAP_URI), dn, password, auto_bind=True)
    conn.search(base, flt, attributes=attributes or [])
    entries = list(conn.entries)
    conn.unbind()
    return entries


def test_demo():
    print('Demo application (classic login form, prefill injection, path mapping)')
    s = requests.Session()
    r = oidc_login(s, 'https://demo.login.localhost/', 'joerg')
    url = urllib.parse.urlsplit(r.url)
    check(r.status_code == 200 and url.netloc == 'demo.login.localhost' and url.path == '/'
          and 'oidcldap_token=' in url.query, f'redirected back with login token ({r.status_code} {r.url})')
    check('oidcldap_pwd' not in r.url and 'oidcldap_user' not in r.url, 'no credentials in the URL')
    check('no-store' in r.headers.get('Cache-Control', ''), 'injected page is not cached')
    user = re.search(r'id="username" value="([^"]*)"', r.text)
    password = re.search(r'id="password" value="([^"]*)"', r.text)
    if not check(bool(user and password), 'login form is pre-filled'):
        return
    user, password = html.unescape(user.group(1)), html.unescape(password.group(1))
    check(user == 'joerg' and len(password) == 16, 'pre-filled username and 16 character password')
    token_url = r.url

    # The user submits the pre-filled form (this request goes directly to the application)
    r = s.post('https://demo.login.localhost/session', data={'username': user, 'password': password})
    check(r.status_code == 200 and 'Logged in as <b>joerg</b>' in r.text, 'login to the application via LDAP')
    check('Jörg Müller' in r.text, 'UTF-8 claims arrive correctly (display name "Jörg Müller")')

    # Directory
    dn = f'uid=joerg,ou=demo,{BASE}'
    check(ldap_bind(dn, password), 'LDAP bind with the ephemeral password')
    check(not ldap_bind(dn, 'wrong-password'), 'LDAP bind with a wrong password fails')
    entries = ldap_search(f'cn=demo,{BASE}', os.environ['LDAP_DEMO_PASSWORD'], f'ou=demo,{BASE}', '(uid=joerg)',
                          ['displayName', 'mail', 'sn', 'userPassword'])
    check(len(entries) == 1 and entries[0].displayName.value == 'Jörg Müller' and entries[0].sn.value == 'Müller',
          'application account reads the user attributes')
    check(len(entries) == 1 and not entries[0].entry_attributes_as_dict.get('userPassword'),
          'application account cannot read the password hash')
    check(not ldap_search(f'cn=grafana,{BASE}', os.environ['LDAP_GRAFANA_PASSWORD'], f'ou=grafana,{BASE}', '(uid=joerg)')
          and not ldap_search(f'cn=grafana,{BASE}', os.environ['LDAP_GRAFANA_PASSWORD'], f'ou=demo,{BASE}', '(uid=joerg)'),
          'other application account cannot see the user')
    check(not ldap_search(None, None, BASE), 'anonymous search finds nothing')

    # Token replay, e.g. reload of the page: treated like no token -> new OIDC login
    r = s.get(token_url, allow_redirects=False)
    check(r.status_code in (302, 303) and r.headers.get('Location') == 'https://login.localhost/services/demo',
          'used login token cannot be redeemed again')

    # Login CSRF: token handed to another browser (without the nonce cookie) is rejected
    attacker_token_url = oidc_login(requests.Session(), 'https://demo.login.localhost/', 'joerg',
                                    stop=lambda url: 'oidcldap_token=' in url)  # attacker logs in, keeps the link
    r2 = requests.Session().get(attacker_token_url, allow_redirects=False)  # victim opens the link
    check(r2.status_code == 403, f'login token without matching nonce cookie is rejected ({r2.status_code})')

    # Forged claim headers sent by the client are removed by mod_auth_openidc; CherryPy maps both spellings to the
    # header OIDCLDAP reads
    for header in ['Oidc-Claim-Preferred-Username', 'OIDC_CLAIM_preferred_username']:
        forged_url = follow(s, 'GET', 'https://login.localhost/oidcldap/demo', stop=lambda url: 'oidcldap_token=' in url,
                            headers={header: 'mallory'})
        r = s.get(forged_url) if isinstance(forged_url, str) else forged_url
        user = re.search(r'id="username" value="([^"]*)"', r.text)
        check(bool(user) and user.group(1) == 'joerg',
              f'forged header {header} ignored, user from the IdP provisioned ({user and user.group(1)})')
    check(not ldap_search(f'cn=demo,{BASE}', os.environ['LDAP_DEMO_PASSWORD'], f'ou=demo,{BASE}', '(uid=mallory)'),
          'no user provisioned for a forged username')

    # A new login rotates the password
    r = oidc_login(s, 'https://demo.login.localhost/', 'joerg')
    new_password = re.search(r'id="password" value="([^"]*)"', r.text)
    if check(bool(new_password), 'second login'):
        new_password = html.unescape(new_password.group(1))
        check(new_password != password and ldap_bind(dn, new_password) and not ldap_bind(dn, password),
              'password rotated on login, old password invalid')

    # Logout via OIDCLDAP clears the session cookie and leads back to the login host
    r = s.get('https://demo.login.localhost/logout', allow_redirects=False)
    check(r.status_code in (302, 303) and r.headers.get('Location') == 'https://login.localhost/'
          and 'demo_session=""' in r.headers.get('Set-Cookie', ''), 'logout clears the session cookie')


def test_grafana():
    print('Grafana (single-page application, script injection)')
    s = requests.Session()
    r = oidc_login(s, 'https://grafana.login.localhost/login', 'alice')
    url = urllib.parse.urlsplit(r.url)
    check(r.status_code == 200 and url.netloc == 'grafana.login.localhost' and url.path == '/login'
          and 'oidcldap_token=' in url.query, f'redirected back with login token ({r.status_code} {r.url})')
    literals = re.findall(r'Input\.value = (.*);', r.text)
    selectors = re.findall(r'querySelector\((.*?)\);', r.text)
    if not check(len(literals) == 2, 'auto-login script injected'):
        return
    user, password = [json.loads(literal) for literal in literals]
    check(user == 'alice' and len(password) == 16, 'script contains username and 16 character password')
    check('input[data-testid="data-testid Username input field"]' in [json.loads(x) for x in selectors],
          'script uses the Grafana selectors')

    # What the injected script does: submit the Grafana login form (this request passes OIDCLDAP)
    r = s.post('https://grafana.login.localhost/login', json={'user': user, 'password': password},
               headers={'Origin': 'https://grafana.login.localhost'})
    check(r.status_code == 200, f'Grafana accepts the ephemeral credentials via LDAP ({r.status_code} {r.text[:100]})')
    cookies = [c.name for c in s.cookies if c.domain.endswith('grafana.login.localhost')]
    check('grafana_session' in cookies, f'Grafana session cookie set ({cookies})')
    check('grafana_session_expiry' in cookies, 'all cookies set by Grafana arrive (several Set-Cookie headers)')
    r = s.get('https://grafana.login.localhost/api/user')
    info = r.json() if r.ok else {}
    check(info.get('login') == 'alice' and info.get('email') == 'alice@example.org',
          f'logged in to Grafana as alice ({r.status_code} {info.get("login")})')

    # Write request passed directly to Grafana (the Host header is not preserved for these requests)
    r = s.put('https://grafana.login.localhost/api/user/preferences', json={'theme': 'light'},
              headers={'Origin': 'https://grafana.login.localhost'})
    check(r.status_code == 200, f'write request to the Grafana API with Origin header ({r.status_code} {r.text[:80]})')

    # Logging in again while still logged in to Grafana: Grafana answers the login page with a redirect, which has
    # to reach the browser (and not be followed by OIDCLDAP on the server side)
    token_url = oidc_login(s, 'https://grafana.login.localhost/login', 'alice', stop=lambda url: 'oidcldap_token=' in url)
    r = s.get(token_url, allow_redirects=False)
    check(r.status_code == 302 and r.headers.get('Location') == '/',
          f'redirect of the application is passed to the browser ({r.status_code} {r.headers.get("Location")})')

    cookies = [c.name for c in s.cookies]
    check('session_id' not in cookies, f'OIDCLDAP sets no cookies of its own besides the nonce ({cookies})')

    r = s.get('https://grafana.login.localhost/logout', allow_redirects=False)
    check(r.status_code in (302, 303) and r.headers.get('Location') == 'https://login.localhost/',
          'logout leads back to the login host')


def test_housekeeping():
    print('Housekeeping (waits until the users have been deleted, up to 5 minutes)')
    account = (f'uid=oidcldap,{BASE}', os.environ['LDAP_OIDCLDAP_PASSWORD'])
    deadline = time.time() + 300
    while time.time() < deadline:
        users = [e.entry_dn for e in ldap_search(*account, BASE, '(objectClass=person)')]
        if not users:
            break
        time.sleep(10)
    check(not users, f'ephemeral users deleted ({users})')
    remaining = sorted(e.entry_dn for e in ldap_search(*account, BASE))
    check(f'uid=oidcldap,{BASE}' in remaining and f'cn=grafana,{BASE}' in remaining and f'ou=demo,{BASE}' in remaining,
          'service account, application accounts and OUs remain')


if __name__ == '__main__':
    # Keycloak first: the login host itself requires an OIDC login and thus the identity provider
    wait_for('http://keycloak.localhost:8080/realms/oidcldap/.well-known/openid-configuration')
    wait_for('https://login.localhost/')
    wait_for('https://grafana.login.localhost/api/health')
    test_demo()
    test_grafana()
    if '--housekeeping' in sys.argv:
        test_housekeeping()
    print(f'\n{len(failures)} check(s) failed' if failures else '\nAll checks passed')
    sys.exit(1 if failures else 0)
