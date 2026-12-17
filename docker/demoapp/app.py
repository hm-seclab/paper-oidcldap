"""Minimal LDAP-only web application for the OIDCLDAP test setup.

It has a classic login form (GET /login, POST /session) and authenticates like typical LDAP-enabled applications:
it searches the user with a read-only bind account and verifies the password with a bind as the user. It knows
nothing about OIDC or OIDCLDAP.
"""

import html
import http.server
import os
import secrets
import urllib.parse

import ldap3
from ldap3.utils.conv import escape_filter_chars

LDAP_URI = os.environ['LDAP_URI']
LDAP_BIND_DN = os.environ['LDAP_BIND_DN']
LDAP_BIND_PASSWORD = os.environ['LDAP_BIND_PASSWORD']
LDAP_SEARCH_BASE = os.environ['LDAP_SEARCH_BASE']
SESSION_COOKIE = 'demo_session'

sessions = dict()  # session id -> user attributes

LOGIN_PAGE = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Demo application</title></head>
<body>
  <h1>Demo application (LDAP login)</h1>
  {message}
  <form method="post" action="/session">
    <p><label>Username <input type="text" id="username" name="username"></label></p>
    <p><label>Password <input type="password" id="password" name="password"></label></p>
    <p><button type="submit" id="login">Login</button></p>
  </form>
</body></html>'''

HOME_PAGE = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Demo application</title></head>
<body>
  <h1>Demo application</h1>
  <p id="user">Logged in as <b>{uid}</b> ({name}, {mail}) via LDAP.</p>
  <p><a href="/logout">Logout</a></p>
</body></html>'''


def ldap_login(username, password):
    """Return the attributes of the user if username and password are valid, otherwise None"""
    if not username or not password:
        return None
    server = ldap3.Server(LDAP_URI, connect_timeout=5)
    with ldap3.Connection(server, LDAP_BIND_DN, LDAP_BIND_PASSWORD, auto_bind=True) as conn:
        conn.search(LDAP_SEARCH_BASE, f'(uid={escape_filter_chars(username)})',
                    attributes=['uid', 'displayName', 'mail'])
        if len(conn.entries) != 1:
            return None
        entry = conn.entries[0]
    user_conn = ldap3.Connection(server, entry.entry_dn, password)
    if not user_conn.bind():
        return None
    user_conn.unbind()
    return {'uid': entry.uid.value, 'name': entry.displayName.value or '', 'mail': entry.mail.value or ''}


class Handler(http.server.BaseHTTPRequestHandler):

    def send_page(self, status, body, headers=None):
        data = body.encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        for key, value in (headers or dict()).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location, headers=None):
        self.send_page(303, '', dict(headers or dict(), Location=location))

    def session(self):
        for part in self.headers.get('Cookie', '').split(';'):
            name, _, value = part.strip().partition('=')
            if name == SESSION_COOKIE and value in sessions:
                return value
        return None

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == '/login':
            self.send_page(200, LOGIN_PAGE.format(message=''))
        elif path == '/home':
            if (sid := self.session()) is None:
                return self.redirect('/login')
            user = {key: html.escape(value) for key, value in sessions[sid].items()}
            self.send_page(200, HOME_PAGE.format(**user))
        elif path == '/logout':
            sessions.pop(self.session(), None)
            self.redirect('/login', {'Set-Cookie': f'{SESSION_COOKIE}=; Path=/; Max-Age=0'})
        else:
            self.redirect('/home')

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != '/session':
            return self.send_page(404, 'Not found')
        length = int(self.headers.get('Content-Length', 0))
        form = urllib.parse.parse_qs(self.rfile.read(length).decode())
        user = ldap_login(form.get('username', [''])[0], form.get('password', [''])[0])
        if user is None:
            return self.send_page(401, LOGIN_PAGE.format(message='<p id="error">Login failed.</p>'))
        sid = secrets.token_urlsafe(32)
        sessions[sid] = user
        self.redirect('/home', {'Set-Cookie': f'{SESSION_COOKIE}={sid}; Path=/; HttpOnly; Secure; SameSite=Lax'})


if __name__ == '__main__':
    http.server.ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
