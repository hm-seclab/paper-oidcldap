"""Browser test of the OIDCLDAP test setup with a real Chromium (Playwright): executes the injected auto-login script.

Run with:  docker compose --profile browser run --rm browser-test
"""

import sys

from playwright.sync_api import expect, sync_playwright

failures = []


def check(condition, message):
    print(('  ok    ' if condition else '  FAIL  ') + message)
    if not condition:
        failures.append(message)


def keycloak_login(page, username, password):
    """Log in at Keycloak if its login form is shown"""
    page.wait_for_load_state()
    if page.locator('#kc-form-login').count():
        page.fill('#username', username)
        page.fill('#password', password)
        page.click('#kc-login')


with sync_playwright() as p:
    # Chromium resolves *.localhost to the loopback interface itself; within the Docker network, map the host names
    # to the containers instead. The test setup uses a self-signed certificate.
    browser = p.chromium.launch(args=['--host-resolver-rules='
                                      'MAP login.localhost apache, MAP *.login.localhost apache, '
                                      'MAP keycloak.localhost keycloak'])
    # A valid locale is required: the Grafana frontend fails to start with the container's default (en-US@posix)
    context = browser.new_context(ignore_https_errors=True, locale='en-US')
    page = context.new_page()
    page.set_default_timeout(30000)

    print('Grafana: OIDC login and automated login by the injected script')
    page.goto('https://grafana.login.localhost/login')
    keycloak_login(page, 'alice', 'alice')
    try:
        # The injected script fills in and submits the Grafana login form; Grafana then navigates to its home page
        page.wait_for_url('https://grafana.login.localhost/', timeout=30000)
        check(True, f'Grafana logged in automatically without user interaction ({page.url})')
    except Exception as e:
        check(False, f'Grafana logged in automatically without user interaction ({page.url}: {e})')
    user = page.evaluate('fetch("/api/user").then(r => r.ok ? r.json() : {})')
    check(user.get('login') == 'alice', f'Grafana session belongs to alice ({user.get("login")})')
    names = [c['name'] for c in context.cookies('https://grafana.login.localhost/')]
    check('grafana_session' in names and 'grafana_session_expiry' in names, f'Grafana cookies set ({names})')

    print('Demo application: single sign-on, pre-filled login form')
    page.goto('https://demo.login.localhost/')
    keycloak_login(page, 'alice', 'alice')  # not expected: the Keycloak session from the Grafana login is reused
    page.wait_for_selector('#password')
    check(page.input_value('#username') == 'alice' and len(page.input_value('#password')) == 16,
          'login form pre-filled with username and ephemeral password')
    page.click('#login')
    try:
        expect(page.locator('#user')).to_contain_text('Logged in as alice', timeout=15000)
        check(True, 'login to the demo application via LDAP')
    except AssertionError as e:
        check(False, f'login to the demo application via LDAP ({e})')

    print('Logout')
    page.goto('https://grafana.login.localhost/logout')
    page.wait_for_load_state()
    check(page.url == 'https://login.localhost/', f'Grafana logout leads to the login host ({page.url})')
    names = [c['name'] for c in context.cookies('https://grafana.login.localhost/')]
    check('grafana_session' not in names, f'Grafana session cookie removed ({names})')

    browser.close()

print(f'\n{len(failures)} check(s) failed' if failures else '\nAll checks passed')
sys.exit(1 if failures else 0)
