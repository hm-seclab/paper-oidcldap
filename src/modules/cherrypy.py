# -*- coding: utf-8 -*-

import asyncio
import cherrypy
import html
import http.cookies
import json
import logging
import os
import re
import requests
import secrets
import string
import threading
import time

from cherrypy._cperror import HTTPRedirect
from looselycoupled import configuration
from looselycoupled import module_threaded

logger = logging.getLogger(__name__)
cfg = configuration.get_config()

TOKEN_COOKIE = 'oidcldap_nonce'  # cookie binding a login token to the browser it was issued to

# Response headers for pages containing credentials: neither the browser nor intermediate caches may store them
NO_STORE_HEADERS = {
    'Cache-Control': 'no-store, no-cache, must-revalidate, proxy-revalidate, max-age=0',
    'Pragma': 'no-cache',
    'Expires': '0',
}

# Built-in service types describing how the login to an application is mediated. Every setting can be overridden
# per service in the configuration (webserver.services.<name>.<setting>).
#   entry_path:     path on the service host the browser is sent to (with the login token) after provisioning
#   path_map:       request paths that are proxied to a different upstream path
#   serve_paths:    paths that are served with a helper page that fetches and modifies another page
#   login_paths:    paths that start a new OIDC login when requested without login token
#   logout_paths:   paths that lead back to the login host when requested without login token
#   logout_cookies: application cookies cleared on logout
#   inject_path:    upstream path whose response gets the credentials injected
#   inject:         'prefill' (set value attributes of the login form fields), 'replace' (serve a page that
#                   fetches the login page and applies the replacements in the browser) or 'script' (fill in and
#                   submit the login form by JavaScript once it has been rendered)
#   prefill_ids:    ids of username and password field (inject='prefill')
#   selectors:      CSS selectors of username field, password field and login button (inject='script')
#   fetch_path:     path on the proxy host that the served page fetches and modifies (inject='replace')
#   replacements:   string replacements applied to the fetched page (inject='replace'); values may use
#                   %(username)s and %(password)s, which are replaced by the quoted and HTML-escaped value
#                   (for use as HTML attribute value, e.g. 'value=%(username)s')
SERVICE_TYPES = {
    'glpi': {
        'entry_path': '/helper.html',
        'path_map': {},
        'serve_paths': ['/helper.html'],
        'login_paths': ['/'],
        'logout_paths': ['/index.php'],
        'logout_cookies': [],
        'inject_path': '/dummy-unused',
        'inject': 'replace',
        'fetch_path': '/index_.php',
        'replacements': {
            'id="login_name"': 'id="login_name" value=%(username)s',
            'id="login_password"': 'id="login_password" value=%(password)s',
            "option value='ldap-1' selected": "option value='ldap-1'",
            "option value='ldap-2'": "option value='ldap-2' selected",
        },
    },
    'grafana': {
        'entry_path': '/login',
        'path_map': {},
        'login_paths': ['/login'],
        'logout_paths': ['/logout'],
        'logout_cookies': ['grafana_session'],
        'inject_path': '/login',
        'inject': 'script',
        'selectors': {'user': 'input[data-testid="data-testid Username input field"]',
                      'password': 'input[data-testid="data-testid Password input field"]',
                      'button': 'button[data-testid="data-testid Login button"]'},
    },
    'savapage': {
        'entry_path': '/',
        'path_map': {'/': '/user'},  # login is done with /user
        'login_paths': ['/'],
        'logout_paths': [],
        'logout_cookies': [],
        'inject_path': '/user',
        'inject': 'script',
        'selectors': {'user': 'input[id="sp-login-user-name"]',
                      'password': 'input[id="sp-login-user-password"]',
                      'button': 'button[id="sp-btn-login-name"]'},
    },
    # Base for further applications with a login form; at least the selectors need to be configured
    'generic': {
        'entry_path': '/',
        'path_map': {},
        'login_paths': ['/'],
        'logout_paths': [],
        'logout_cookies': [],
        'inject_path': '/',
        'inject': 'script',
    },
}

# Page served with serve_path
SERVED_PAGE = '''<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>OIDCLDAP Application Login Webpage</title>
</head>
<body>
    <div id="content">
        <!-- Content will be loaded here. -->
    </div>
    <script>
        function replaceGlobally(original, searchTxt, replaceTxt) {
            const regex = new RegExp(searchTxt, 'g');
            return original.replace(regex, replaceTxt) ;
        }

        async function fetchAndModifyWebpage(url) {
            try {
                // Fetch the webpage content
                const response = await fetch(url);
                if (!response.ok) {
                    throw new Error(`HTTP error! Status: ${response.status}`);
                }
                // Get the text content from the response
                let htmlContent = await response.text();
                const replacements = %(replacements)s;
                for (const [searchTxt, replaceTxt] of Object.entries(replacements)) {
                    // Note: a replacement function inserts the text literally (no $& and similar patterns)
                    htmlContent = htmlContent.replace(searchTxt, () => replaceTxt);
                }
                // Show code for debugging or replace page
                if (0) {
                    var textNode = document.createTextNode(htmlContent);
                    document.getElementById('content').appendChild(textNode);
                } else {
                    document.open();
                    document.write(htmlContent);
                    document.close();

                    window.onload = function() {
                        // Locate the login button and login
                        const loginButton = document.querySelector('button[name="submit"]');
                        if (loginButton) {
                            loginButton.focus();
                            loginButton.click();
                        }
                    }
                }
            } catch (error) {
                console.error('Failed to fetch and modify webpage:', error);
            }
        }

        setTimeout(function() {
            fetchAndModifyWebpage(%(fetch_path)s);
        }, 500);
    </script>
</body>
</html>'''

# Script injected into login pages for inject='script'
LOGIN_SCRIPT = '''<script>
document.addEventListener("DOMContentLoaded", () => {
    function doAutoLogin() {
        const userInput = document.querySelector(%(user_selector)s);
        const passwordInput = document.querySelector(%(password_selector)s);
        if (userInput && passwordInput) {
            userInput.focus();
            userInput.value = %(username)s;
            passwordInput.focus();
            passwordInput.value = %(password)s;
            // Locate the login button and login
            const loginButton = document.querySelector(%(button_selector)s);
            if (loginButton) {
                loginButton.focus();
                loginButton.click();
            } else {
                // If the button is not found, try again later
                requestAnimationFrame(doAutoLogin);
            }
        } else {
            // If one of the input fields is not found, try again later
            requestAnimationFrame(doAutoLogin);
        }
    }

    // Start trying to login
    doAutoLogin();
});
</script>'''


class RawSetCookie(http.cookies.Morsel):
    """Cookie whose Set-Cookie header value is passed on unchanged (used for cookies set by upstream applications)"""

    def __init__(self, header_value):
        super().__init__()
        self.header_value = header_value

    def OutputString(self, attrs=None):
        return self.header_value


def load_settings():
    """Read and validate login host, token lifetime and services from the configuration"""
    login_host = str(cfg.get_item('webserver.login_host', '')).lower()
    if not login_host:
        raise ValueError('Configuration item [webserver.login_host] is missing')
    cfg.set_item_default('webserver.token_lifetime', 60)
    token_lifetime = int(cfg.get_item('webserver.token_lifetime'))
    services = dict()
    for name, service_cfg in cfg.get_item('webserver.services', dict()).items():
        name = str(name)
        service_cfg = service_cfg or dict()
        # The name is used as DNS label of the service host <name>.<login_host> and as LDAP OU
        if not re.fullmatch(r'[a-z0-9]([a-z0-9-]*[a-z0-9])?', name):
            raise ValueError(f'Invalid service name [{name}]; use lowercase letters, digits and dashes')
        service_type = service_cfg.get('type')
        if service_type not in SERVICE_TYPES:
            raise ValueError(f'Service [{name}] has unknown type [{service_type}]; known types are {list(SERVICE_TYPES)}')
        upstream = str(service_cfg.get('upstream', ''))
        if not re.fullmatch(r'https?://[^/?#]+(/[^?#]*)?', upstream):
            raise ValueError(f'Service [{name}] needs an upstream URL like https://app.example.org')
        settings = dict(SERVICE_TYPES[service_type])
        unknown = set(service_cfg) - set(settings) - {'type', 'upstream', 'prefill_ids', 'selectors'}
        if unknown:
            raise ValueError(f'Service [{name}] has unknown settings {sorted(unknown)}')
        settings.update(service_cfg)
        settings['upstream'] = upstream.rstrip('/')
        for key in ['login_paths', 'logout_paths', 'logout_cookies']:
            if not isinstance(settings[key], list):
                raise ValueError(f'Service [{name}]: setting [{key}] must be a list')
        if not isinstance(settings['path_map'], dict):
            raise ValueError(f'Service [{name}]: setting [path_map] must be a mapping')
        for key in ['entry_path', 'inject_path']:
            if not str(settings[key]).startswith('/'):
                raise ValueError(f'Service [{name}]: setting [{key}] must start with "/"')
        if 'fetch_path' in settings and not str(settings['fetch_path']).startswith('/'):
            raise ValueError(f'Service [{name}]: setting [fetch_path] must start with "/"')
        if settings['inject'] == 'prefill':
            required = {'user', 'password'} - set(settings.get('prefill_ids', dict()))
        elif settings['inject'] == 'replace':
            if 'fetch_path' not in settings:
                raise ValueError(f'Service [{name}] lacks setting [fetch_path] for inject method [replace]')
            replacements = settings.get('replacements', dict())
            if not isinstance(replacements, dict) or not replacements or \
               not all(isinstance(key, str) and isinstance(value, str) for key, value in replacements.items()):
                raise ValueError(f'Service [{name}]: setting [replacements] must be a non-empty mapping of strings')
            for key, value in replacements.items():
                try:
                    value % { 'username': '', 'password': '' }
                except (KeyError, ValueError, TypeError):
                    raise ValueError(f'Service [{name}]: replacement value [{key}] may only use %(username)s and %(password)s')
            required = set()  # requirements checked above
        elif settings['inject'] == 'script':
            required = {'user', 'password', 'button'} - set(settings.get('selectors', dict()))
        else:
            raise ValueError(f'Service [{name}] has unknown inject method [{settings["inject"]}]')
        if required:
            raise ValueError(f'Service [{name}] lacks {sorted(required)} for inject method [{settings["inject"]}]')
        services[name] = settings
    if not services:
        raise ValueError('No services configured in [webserver.services]')
    return login_host, token_lifetime, services


class WebApp():

    def __init__(self, exec_task_threadsafe, enqueue_task_threadsafe, trigger_event_threadsafe, get_config, login_host, token_lifetime, services):
        """Instance initialization"""
        self.exec_task_threadsafe = exec_task_threadsafe
        self.enqueue_task_threadsafe = enqueue_task_threadsafe
        self.trigger_event_threadsafe = trigger_event_threadsafe
        self.get_config = get_config
        self.login_host = login_host  # host serving the OIDC-protected /oidcldap/<service> endpoints
        self.token_lifetime = token_lifetime  # seconds a one-time login token can be redeemed
        self.services = services  # service name -> settings (see SERVICE_TYPES)
        self.hosts = { f'{name}.{login_host}': name for name in services }  # service host -> service name
        self.tokens = dict()  # one-time login tokens: token -> (nonce, username, password, expiry)
        self.tokens_lock = threading.Lock()

    @staticmethod
    def generate_random_string(length, characters=None):
        """Generate a random string of given length"""
        # Define the character set we want: letters, digits, and specific special characters
        if characters is None:
            characters = string.ascii_letters + string.digits + '_-.,;:#+'
        # Generate a string by randomly selecting 'length' characters from 'characters'
        # Note: use a CSPRNG; the 'random' module (Mersenne Twister) is predictable from observed outputs
        rndstr = ''.join(secrets.choice(characters) for _ in range(length))
        return rndstr

    @staticmethod
    def js_string(value):
        """Encode a value as JavaScript literal that is safe to embed in an HTML script element"""
        # json.dumps escapes quotes, backslashes and non-ASCII characters (incl. U+2028/U+2029); additionally
        # escape characters that would allow closing the script element or opening an HTML comment
        return json.dumps(value).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')

    @staticmethod
    def html_attribute(value):
        """Encode a value as quoted HTML attribute value"""
        return '"' + html.escape(value, quote=True) + '"'

    def issue_token(self, username, password):
        """Store credentials server-side and return a one-time token and a nonce binding it to the browser"""
        token = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self.tokens_lock:
            self.tokens = { k: v for k, v in self.tokens.items() if v[3] > now }  # purge expired tokens
            self.tokens[token] = (nonce, username, password, now + self.token_lifetime)
        return token, nonce

    def redeem_token(self, token):
        """Return (username, password) for a valid token or None if unknown/expired; a token can be redeemed once"""
        with self.tokens_lock:
            entry = self.tokens.pop(token, None)
        if (entry is None) or (entry[3] <= time.monotonic()):
            return None
        nonce, username, password, _ = entry
        # Only the browser that went through the OIDC login may redeem the token (prevents login CSRF)
        cookie = cherrypy.request.cookie.get(TOKEN_COOKIE)
        # Note: compare as bytes, since compare_digest() raises an exception for strings with non-ASCII characters
        if (cookie is None) or not secrets.compare_digest(cookie.value.encode(), nonce.encode()):
            logger.warning(f'Login token for [{username}] redeemed without matching nonce cookie; rejected')
            raise cherrypy.HTTPError(403, f'Invalid login link; please start again at https://{self.login_host}/')
        return username, password

    @staticmethod
    def get_claim(name):
        """Return the value of the given claim request header or None if it is missing or empty"""
        # Note: empty headers are treated like missing ones (e.g. set by Apache for claims not released by the IdP)
        value = cherrypy.request.headers.get(name)
        if not value:
            return None
        # Header values are decoded as ISO-8859-1 by CherryPy, while the claims are passed UTF-8 encoded
        try:
            return value.encode('latin-1').decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            return value  # not UTF-8 encoded (e.g. mod_auth_openidc configured to pass claims as ISO-8859-1)

    def handle_service(self, service):
        if service in self.services:
            username = self.get_claim('Oidc-Claim-Preferred-Username')
            if not username:
                raise cherrypy.HTTPError(403, f'No username found; header Oidc-Claim-Preferred-Username is missing or empty')
            password = self.generate_random_string(16)
            attrs = dict()
            if name := self.get_claim('Oidc-Claim-Name'):
                attrs['displayName'] = name
            if givenname := self.get_claim('Oidc-Claim-Given-Name'):
                attrs['givenName'] = givenname
            if familyname := self.get_claim('Oidc-Claim-Family-Name'):
                attrs['sn'] = familyname
            if email := self.get_claim('Oidc-Claim-Email'):
                attrs['mail'] = email
            self.exec_task_threadsafe('ldap.ensure_user', username=username, password=password, ou=service, attrs=attrs)
            # Pass credentials to the proxy via a one-time token instead of the URL (browser history, logs, referer)
            token, nonce = self.issue_token(username, password)
            # The cookie domain covers the login host and its subdomains <service>.<login host> where the token is redeemed
            cookie = cherrypy.response.cookie
            cookie[TOKEN_COOKIE] = nonce
            cookie[TOKEN_COOKIE]['domain'] = self.login_host
            cookie[TOKEN_COOKIE]['path'] = '/'
            cookie[TOKEN_COOKIE]['max-age'] = self.token_lifetime
            cookie[TOKEN_COOKIE]['secure'] = True
            cookie[TOKEN_COOKIE]['httponly'] = True
            cookie[TOKEN_COOKIE]['samesite'] = 'Lax'
            entry_path = self.services[service]['entry_path']
            raise cherrypy.HTTPRedirect(f'https://{service}.{self.login_host}{entry_path}?oidcldap_token={token}')
        else:
            raise cherrypy.HTTPError(404, f'Service "{service}" not found')

    def inject_credentials(self, settings, content, username, password):
        """Inject the credentials into the login page of an application"""
        if settings['inject'] == 'prefill':
            for field, value in [('user', username), ('password', password)]:
                field_id = settings['prefill_ids'][field]
                content = content.replace(f'id="{field_id}"', f'id="{field_id}" value="{html.escape(value)}"')
        elif settings['inject'] == 'script':
            selectors = settings['selectors']
            addcontent = LOGIN_SCRIPT % { 'user_selector': self.js_string(selectors['user']),
                                          'password_selector': self.js_string(selectors['password']),
                                          'button_selector': self.js_string(selectors['button']),
                                          'username': self.js_string(username),
                                          'password': self.js_string(password) }
            addcontent += '\n  '
            content = content.replace('</body>', addcontent + '</body>')
        return content

    def proxy_request(self, service, params, credentials=None):
        """Proxy the request to another host"""
        settings = self.services[service]
        disable_caching = False
        # Craft target url incl. special case handling
        path_info = cherrypy.request.path_info
        path_info = settings['path_map'].get(path_info, path_info)
        target_url = settings['upstream'] + path_info
        logger.info(f'Proxy [{cherrypy.request.method}] request to [{target_url}] for [{cherrypy.request.remote.ip}]')
        # Get the incoming headers from the client
        incoming_headers = cherrypy.request.headers
        # Set up headers to pass to the target server
        headers = dict()
        #   commented to not overwrite existing headers
        #headers = {
        #    'X-Forwarded-For': cherrypy.request.remote.ip,
        #    'X-Forwarded-Proto': cherrypy.request.scheme,
        #    'X-Forwarded-Host': incoming_headers.get('Host', ''),
        #    'X-Forwarded-Port': str(cherrypy.server.socket_port),
        #}
        # Pass on selected headers
        for key, value in incoming_headers.items():
            headers[key] = value
        # Get request data (based on https://stackoverflow.com/questions/7982518/cherrypy-request-body-read-error)
        data = None
        if cherrypy.request.method in ['POST', 'PUT', 'PATCH', 'DELETE']:
            data = cherrypy.request.body.read()
        # Forward the request to the target server
        try:
            # Note: To not check certificate validity, add "verify=False"
            #response = requests.request(method=cherrypy.request.method, url=target_url, headers=headers, data=data, params=params, verify=certifi.where(), timeout=10)
            # Note: redirects are passed on to the browser instead of being followed here
            response = requests.request(method=cherrypy.request.method, url=target_url, headers=headers, data=data, params=params, timeout=10, allow_redirects=False)
        except requests.RequestException as e:
            logger.warn(f'Exception when accessing upstream server: {str(e)}')
            # Bad Gateway
            raise cherrypy.HTTPError(502, str(e))
        # Modify content from remote server if required
        content = response.content
        logger.info(f'Upstream server returned http status {response.status_code} with content length {len(content)}')
        newcontent = content
        if (credentials is not None) and (path_info == settings['inject_path']):
            # Only the login page is decoded and modified; all other content (incl. binary data) is passed on as is
            newcontent = self.inject_credentials(settings, content.decode(), *credentials).encode()
        if content != newcontent:
             disable_caching = True
        # Pass on headers with modifications (disable caching)
        proxy_headers = {key: value for key, value in response.headers.items() if key.lower() not in ['cache-control', 'expires', 'etag', 'transfer-encoding', 'content-length', 'set-cookie']}
        if disable_caching:
            proxy_headers.update(NO_STORE_HEADERS)
        for key, value in proxy_headers.items():
            if key == 'Content-Encoding':  # don't pass on encoding since we already decoded it and will encode it anew
                continue
            if (key.lower() == 'location') and value.startswith(settings['upstream'] + '/'):
                value = value[len(settings['upstream']):]  # keep the browser on the proxy host
            cherrypy.response.headers[key] = value
        # Pass on cookies one by one: requests merges several Set-Cookie headers into a single comma-separated one,
        # which browsers cannot split. CherryPy emits one Set-Cookie header per entry of the response cookie.
        for index, header_value in enumerate(response.raw.headers.getlist('Set-Cookie')):
            name = header_value.partition('=')[0].strip()
            dict.__setitem__(cherrypy.response.cookie, f'upstream-{index}-{name}', RawSetCookie(header_value))
        # Answer request with modified content and prepared headers
        status_code = response.status_code
        cherrypy.response.status = status_code
        return newcontent

    @cherrypy.expose
    def default(self, *args, oidcldap_token='', **kwargs):
        """Handle all requests"""
        server = cherrypy.request.headers.get('Host', '').partition(':')[0].lower()
        params = kwargs
        # Handle service paths
        if server == self.login_host:
            if (len(args) > 0) and args[0] == 'oidcldap':
                try:
                    service = args[1]
                except IndexError:
                    service = ''
                self.handle_service(service)
            else:
                raise cherrypy.HTTPError(404, 'Page not found')
        service = self.hosts.get(server)
        if service is None:
            # Only proxy configured services; otherwise the Host header would select arbitrary upstream hosts
            raise cherrypy.HTTPError(404, 'Page not found')
        settings = self.services[service]
        # Redeem login token; an unknown or already used token (e.g. page reload) is treated like no token,
        # so that the login paths below redirect to a fresh OIDC login
        credentials = self.redeem_token(oidcldap_token) if oidcldap_token else None
        # Handle special paths
        path_info = cherrypy.request.path_info
        if cherrypy.request.method == 'GET':
            if path_info in settings.get('serve_paths', []):  # serve page
                if credentials is None:
                    # Without credentials, the page would submit a login that fails: start a new OIDC login instead
                    raise cherrypy.HTTPRedirect(f'https://{self.login_host}/services/{service}')
                username, password = credentials
                # The credentials are inserted as HTML attribute values: quote them and escape them for HTML (the
                # replacements as a whole are then embedded as JavaScript literal into the script element)
                values = { 'username': self.html_attribute(username), 'password': self.html_attribute(password) }
                replacements = { key: value % values for key, value in settings['replacements'].items() }
                page = SERVED_PAGE % { 'fetch_path': self.js_string(settings['fetch_path']),
                                       'replacements': self.js_string(replacements) }
                cherrypy.response.headers['Content-Type'] = 'text/html;charset=utf-8'
                cherrypy.response.headers.update(NO_STORE_HEADERS)
                return page.encode()
        if (credentials is None) and (cherrypy.request.method == 'GET'):
            if path_info in settings.get('login_paths', []):  # handle login
                # Note: Apache redirects /services/<service> to /oidcldap/<service>; in production, this detour avoided
                # sporadic "Bad Request" errors of the OIDC login (cause unknown, see examples/apache/oidcldap.conf)
                raise cherrypy.HTTPRedirect(f'https://{self.login_host}/services/{service}')
            if path_info in settings.get('logout_paths', []):  # handle logout
                # Clear the specified cookies
                for cookie_name in settings['logout_cookies']:
                    if cookie_name in cherrypy.request.cookie:
                        cherrypy.response.cookie[cookie_name] = ''
                        cherrypy.response.cookie[cookie_name]['expires'] = 0
                raise cherrypy.HTTPRedirect(f'https://{self.login_host}/')
        # Proxy all other requests to another host
        return self.proxy_request(service, params, credentials)

def prepare_webapp(exec_task_threadsafe, enqueue_task_threadsafe, trigger_event_threadsafe, get_config):
    """Runs the CherryPy web application with the provided configuration data"""
    script_path = os.path.dirname(os.path.abspath(__file__))
    login_host, token_lifetime, services = load_settings()
    logger.info(f'Serving login host [{login_host}] for services {list(services)}')
    app = WebApp(exec_task_threadsafe, enqueue_task_threadsafe, trigger_event_threadsafe, get_config, login_host, token_lifetime, services)
    # Listen on localhost only by default: requests must pass the Apache reverse proxy, since the service
    # trusts the Oidc-Claim-* headers set there by mod_auth_openidc
    cfg.set_item_default('webserver.socket_host', '127.0.0.1')
    cfg.set_item_default('webserver.socket_port', 8080)
    cherrypy.config.update({'server.socket_host': cfg.get_item('webserver.socket_host'),
                            'server.socket_port': cfg.get_item('webserver.socket_port'),
                           })
    # Disable autoreload (cannot listen at a port <1024 after dropping root privileges)
    cherrypy.config.update({'engine.autoreload.on': False})
    cherrypy.config.update({'server.shutdown_timeout': 1})
    # Select environment
    cherrypy.config.update({'environment': 'production'})
    # Configure the web application
    app_conf = {
       '/': {
            'tools.staticdir.root': os.path.join(script_path, 'webroot'),
            },
    }
    # Prepare CherryPy
    cherrypy.tree.mount(app, config=app_conf)
    # Return reference to app object
    return app


class CherryPyServer(module_threaded.ModuleThreaded):
    """Application module for a CherryPy webserver"""

    async def initialize(self):
        """Module initialization"""
        self.app = prepare_webapp(self.exec_task_threadsafe, self.enqueue_task_threadsafe, self.trigger_event_threadsafe, self.get_config)

#    async def add_log_entry(self, metadata, text):
#        """Adds a log entry to the log dictionary"""
#        return self.app.add_line(text)
#
#    async def on_my_simple_example_event(self, metadata, param):
#        """React on event notification"""
#        await self.add_log_entry(metadata, param)

    def thread_run(self):
        logger.info('Starting CherryPy webserver...')
        cherrypy.engine.start()
        while not self.event_no_longer_active.is_set():
            time.sleep(1)
        logger.info('Stopping CherryPy webserver...')
        cherrypy.engine.exit()
        # Don't call the following as it also attempts to wait for non-CherryPy-threads in a blocking manner
        #cherrypy.engine.block()  # wait for the engine to complete the shutdown
        logger.info('CherryPy webserver stopped')


module_class = CherryPyServer
