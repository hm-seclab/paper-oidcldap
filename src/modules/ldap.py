import enum
import ldap3
import logging
import threading
import time

from looselycoupled import configuration
from looselycoupled import module


logger = logging.getLogger(__name__)
cfg = configuration.get_config()


class Operations(enum.Enum):
    SEARCH = 0
    ADD = 1
    MODIFY = 2
    DELETE = 3


class LDAPInterface:
    def __init__(self, server_uri, base, bind_dn, bind_pwd):
        """Initialization"""
        self.base = base
        self.server = ldap3.Server(server_uri, get_info=ldap3.ALL, connect_timeout=5)
        self.bind_dn = bind_dn
        self.bind_pwd = bind_pwd
        self.connection = None
        self.lock = threading.Lock()

    def join(self, obj, relbase=None):
        """Joins parts of a distinguished name: obj+relbase+base"""
        return ','.join([s for s in [obj, relbase, self.base] if (s is not None) and (s != '')])

    def call(self, conn, op, *args, **kwargs):
        """Perform the specified LDAP operation with the given parameters"""
        if op == Operations.SEARCH:
            return conn.search(*args, **kwargs)
        elif op == Operations.ADD:
            return conn.add(*args, **kwargs)
        elif op == Operations.MODIFY:
            return conn.modify(*args, **kwargs)
        elif op == Operations.DELETE:
            return conn.delete(*args, **kwargs)
        else:
            logger.critical(f'Unexpected operation [{op}]')

    def call_with_retry(self, op, *args, **kwargs):
        """Perform an LDAP operation with automatic retry"""
        # Note: We do not make use of pooling etc. so far, see https://ldap3.readthedocs.io/en/latest/connection.html
        # We implement an own retry mechanism with exponential backoff
        next_retry = 1
        while True:
            try:
                with self.lock:
                    if self.connection is None:
                        self.connection = ldap3.Connection(self.server, self.bind_dn, self.bind_pwd, client_strategy=ldap3.SAFE_SYNC, auto_bind=True, receive_timeout=3)
                        logger.info('New LDAP connection opened')
                    conn = self.connection  # in worst case, two threads attempt to use the same stale connection object (that use is thread-safe by ldap3)
                result_all = self.call(conn, op, *args, **kwargs)
                return result_all  # return 4-tuple (status, result, response, request)
            except (ldap3.core.exceptions.LDAPSessionTerminatedByServerError,
                    ldap3.core.exceptions.LDAPSocketOpenError,
                    ldap3.core.exceptions.LDAPSocketSendError,
                    ldap3.core.exceptions.LDAPSocketReceiveError,
                    ldap3.core.exceptions.LDAPBindError) as e:
                with self.lock:
                    self.connection = None
                logger.info(f'Handling LDAP connection error [{e}]...')
                logger.warning(f'LDAP connection error, attempting retry in {next_retry} seconds')
                time.sleep(next_retry)
                if next_retry < 30:
                    next_retry *= 2  # exponential backoff

    def search(self, filter, attributes, relbase=None):
        """Query the LDAP directory"""
        base_dn = self.join(None, relbase)
        status, result, response, _ = self.call_with_retry(Operations.SEARCH, base_dn, filter, attributes=attributes)
        # Note: ldap3 returns a false status also for a successful search without results, so we check the result code
        if result.get('result', -1) != 0:
            logger.info(f'Searching LDAP directory failed: {result.get("description", "no description returned")}')
            return None
        # Construct and return dictionary with "dn: attributes"
        d = dict()
        for item in response:
            if item.get('type') == 'searchResEntry':  # skip search result references
                d[item['dn']] = item['attributes']
        return d

    def ensure_ou_exists(self, ou, relbase=None):
        """Ensure that the given organizational unit exists"""
        ou_dn = self.join(f'ou={ou}', relbase)
        base_dn = self.join(None, relbase)
        status, result, response, _ = self.call_with_retry(Operations.SEARCH, base_dn, f'(ou={ou})', attributes=['ou'])
        if not response:
            logger.info(f'The OU [{ou}] does not exist; creating it')
            status, result, response, _ = self.call_with_retry(Operations.ADD, ou_dn, ['organizationalUnit'], {'ou': ou})
            if not status:
                logger.error(f'Adding OU [{ou}] failed: {self.connection.result}')
        else:
            logger.debug(f'The OU [{ou}] already exists.')

    def ensure_user_exists(self, uid, relbase, attributes, password):
        """Ensure that the Simple Security Object exists with specified attributes and password"""
        rdn = f'uid={uid}'
        user_dn = self.join(rdn, relbase)
        base_dn = self.join(None, relbase)
        pwdhash = None
        if password is not None:
            pwdhash = ldap3.utils.hashed.hashed(ldap3.HASHED_SALTED_SHA, password)
        status, result, response, _ = self.call_with_retry(Operations.SEARCH, user_dn, search_scope='BASE', search_filter='(objectClass=*)', attributes=['*'])
        if not response:
            logger.info(f'The user [{uid}] does not exist; creating...')
            attributes.setdefault('sn', uid)  # mandatory for objectClass person; used if no family name claim is available
            attributes.update({'uid': uid, 'cn': uid, 'userPassword': pwdhash})
            status, result, response, _ = self.call_with_retry(Operations.ADD, user_dn, ['simpleSecurityObject', 'inetOrgPerson'], attributes)
            if not status:
                logger.error(f'Adding user [{uid}] failed: {self.connection.result}')
        else:
            logger.debug(f'The user [{uid}] already exists and thus does not need to be created')
            entry = response[0]
            attrs = entry.get('attributes', dict())
            # Identify all attributes with non-matching list items
            changes = { key: value for key, value in attributes.items() if (value != attrs.get(key, ['[non-existing attribute]'])[0]) }
            # Filter again by comparing attribute values as string (relevant for attributes that are not returned as list)
            changes = { key: value for key, value in changes.items() if (value != attrs.get(key, '[non-existing attribute]')) }
            if pwdhash is not None:
                changes['userPassword'] = pwdhash
            if changes:
                # Only log attribute names; values contain the password hash and personal data
                logger.info(f'The user [{uid}] already exists; updating attributes {list(changes.keys())}')
                changes = { key: [(ldap3.MODIFY_REPLACE, [value])] for key, value in changes.items() }
                status, result, response, _ = self.call_with_retry(Operations.MODIFY, user_dn, changes)
                if not status:
                    logger.error(f'Updating user [{user_dn}] attributes {list(changes.keys())} failed: {self.connection.result}')

    def delete_user(self, uid, relbase):
        """Delete a user from the directory"""
        rdn = f'uid={uid}'
        user_dn = self.join(rdn, relbase)
        logger.info(f'Deleting the user [{user_dn}]...')
        status, result, response, _ = self.call_with_retry(Operations.DELETE, user_dn)
        if not status:
            logger.error(f'Deleting user [{uid}] failed: {self.connection.result}')


class ModuleLDAP(module.Module):

    async def initialize(self):
        """Initialize module"""
        cfg.set_item_default('ldap.server_uri', 'ldap://localhost')
        server_uri = cfg.get_item('ldap.server_uri')
        # No default for the base: entries are created and deleted (housekeeping) below it
        base = cfg.get_item('ldap.base')
        if not base:
            raise ValueError('Configuration item [ldap.base] is missing')
        cfg.set_item_default('ldap.bind_dn', 'uid=admin,' + base)
        bind_dn = cfg.get_item('ldap.bind_dn')
        bind_pwd = cfg.get_item('ldap.bind_pwd', '')
        if not bind_pwd:
            logger.warning('No bind password set')
        self.ldap = LDAPInterface(server_uri, base, bind_dn, bind_pwd)

    async def get_base(self, metadata):
        """Returns the LDAP base"""
        return self.ldap.base

    async def search(self, metadata, filter, attributes, relbase=None):
        """Query the LDAP directory"""
        return self.ldap.search(filter, attributes, relbase)

    async def delete_user(self, metadata, dn):
        """Delete a user from the LDAP directory"""
        relpart = dn.removesuffix(',' + self.ldap.base)
        uid,_, relbase = relpart.partition(',')
        uid = uid.removeprefix('uid=')
        self.ldap.delete_user(uid, relbase)

    async def ensure_user(self, metadata, username, password, ou=None, attrs=dict()):
        """Ensuring that the given user exists with proper attributes"""
        logger.info(f'Ensuring that user [{username}] exists with proper attributes')
        if ou is not None:
            ou = f'ou={ou}'
        self.ldap.ensure_user_exists(username, ou, attrs, password)


module_class = ModuleLDAP
