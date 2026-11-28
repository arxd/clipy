'''
Terminology:
    Client:  A browser / phone / or native device (clipy)
    ClientState:  IndexedDB / SQLite client-side state
    User: A human that is using an account
    Account: A id with associated capabilities for calling API commands
    Capabilities:  Roles and permissions associated with an account
    ClientID: A random token stored on a secure, HttpOnly cookie that identifies a `client`.
    WSToken: A small, short-lived, encrypted token that identifies an account.  It is kept only for a short time in memory and is used to establish a websocket connection as an authenticated user.  As part of a heartbeat, a new token will be periodically sent via the websocket which can be used in the event of short network inturruptions.
'''
import hashlib, secrets
from functools import cached_property
from cli import ConfigVar
from . import caps_defs, root_pw, OutOfDate
from .ws_client import client_hash
from libclipy.lib.postgres.db import DB
from libclipy.lib.postgres.schema import Table, Bigint, Jsonb, Time, Bool, NULL, Bytes, Username, FieldObject


async def PBKDF2(value, salt):
    ''' Further hash a sha256(plain_pw) password hash received from the client '''
    # FIXME: get this heavy computation out of the server loop
    return hashlib.pbkdf2_hmac('sha256', str(value).encode(), salt, 600000)



class Caps(FieldObject):
    pg_type = 'VARCHAR(32)[]'

    def __contains__(self, caps):
        if isinstance(caps, str): caps = caps.split()
        return any(c in self.cap_set for c in caps)


    def cast(self, v):
        ''' We could be given a Caps object, space-separated roles string, a list of roles strings.
        '''
        if isinstance(v, Caps): return v.value
        return v.split() if isinstance(v, str) else list(v)

    
    @cached_property
    def cap_set(self):
        dfns = caps_defs.v
        caps = set()
        def _collect(names):
            for p in names.split():
                if dfns[p]: _collect(dfns[p])
                else: caps.add(p)
        for c in self.value: _collect(c)
        return caps


    def to_db(self, record):
        if (d:=self.any_depricated()): raise ValueError(f"Depricated caps: {d}")
        return self.value


    def any_depricated(self):
        deprecated = set(caps_defs.v.get('__deprecated__', '').split())
        return (self.cap_set & deprecated) | (set(self.value) & deprecated)


    def for_client(self):
        return [c for c in self.cap_set if c.startswith('_')]

    

class AuthClient(Table):
    ''' Maintain a set of client authentication tokens (ClientID).
    A ClientID is a random string that a user sends when trying to get a WSToken
    '''
    client_id_key = ConfigVar('AuthClient.client_id_key The encryption key for id_to_b32()', default=b'\x00'*16)

    id = Bigint(key='auto')
    token_hash = Bytes(doc="This is the first 16 bytes of sha256(ClientID) so that a leaked table doesn't expose them")
    device_hash = Bigint(nullable=True, doc="A number unique to this client such as sha256(user_agent)[:8]")
    device_info = Jsonb(nullable=True, doc="{'os':'ios, android, macos, pc, etc.', 'name':'safari, chrome, clipy, etc.', 'version':'1.2.5', 'build_fingerprint':'...', 'bundle_id':'...'}  (APPI 個人情報)")
    iat = Time(doc="When this token was issued")



class AuthAccount(Table):
    ''' Users login to accounts.  The accounts have permissions.
    '''
    client_id_key = ConfigVar('AuthAccount.client_id_key The encryption key for id_to_b32()', default=b'\x00'*16)

    id = Bigint(key='auto')
    name = Username(key='unique', doc="Freely chosen name associated with the pw_hash")
    salt = Bytes(doc="random 16 byte salt for pw_hash (never sent to client)")
    pw_hash = Bytes(doc="PBKDF2(sha256(raw_password + client_salt) + auth_accounts.salt)")
    caps = Caps(doc="A list of roles and permissions")
    iat = Time(doc="When this account was created")
    mat = Time(doc="When this account was modified (This will be monotonically incresing)")


    def __repr__(self):
        return f"{self:c}"

    
    def __format__(self, fmt):
        s = f"acnt_{self.id_to_b32() if hasattr(self, 'id') else 'NEW'}"
        if 'c' in fmt: s += repr(self.caps.value) if isinstance(self.__dict__.get('caps'), Caps) else '[??]'
        return s


    @classmethod
    async def get(self, db, *, name=None, id=None):
        if not bool(name) ^ bool(id): raise ValueError(f"Set id OR name")
        return await AuthAccount.select_one(db, where='name=%s' if id is None else 'id=%s', values=(name or id,), record=True)


    async def create(self, db, *, iat):
        self.salt = secrets.token_bytes(16)
        self.pw_hash = await PBKDF2(self.client_pw_hash, self.salt)
        self.iat = iat
        self.mat = iat
        return await self.insert(db)


    def client_info(self):
        return {'id': self.id_to_b32(), 'caps': self.caps.for_client()}


class AuthClientAccount(Table):
    ''' A cient may login to different accounts
    '''
    client_id = Bigint(key='joint_primary', foreign_key='AuthClient(id)')
    account_id = Bigint(key='joint_primary', foreign_key='AuthAccount(id)')
    remember_me = Bool(doc="Are we allowed to do automatic logins for this account on this client?")
    lru = Time(nullable=True, doc="When a WSToken was last minted for this account (ignoring token refreshes)")



class AuthApi(DB):

    @DB.rw()
    async def upgrade(self, *, db):
        await AuthClient.create_table(db)
        await AuthAccount.create_table(db)
        await AuthClientAccount.create_table(db)
        await db.execute("CREATE INDEX auth_client_account__account_id ON AuthClientAccount(account_id)") # For lookups by account_id
        await db.execute("CREATE INDEX IF NOT EXISTS auth_client__iat ON AuthClient(iat)") # So we can easily query the old tokens
    # Add the root account
        await self.account_set(db=db, name='root', client_pw_hash=client_hash(root_pw.v), caps='root')
    

    @DB.ro()
    async def account_get(self, *, db, name=None, id=None):
        return await AuthAccount.get(db, name=name, id=id)


    @DB.rw()
    async def account_set(self, *, db, name=None, id=None, client_pw_hash=None, caps=None):
        ''' Create the account, or change some fields

        This is idempotent because we make sure that the update_at time is always increasing.
        Raises OutOfDate() if the current state is newer than the state we are trying to set.
        '''
        account = await AuthAccount.get(db, name=name, id=id)
    # Create a new account
        if account is None:
            account = AuthAccount(name=name, client_pw_hash=client_pw_hash, caps=caps)
            return await account.create(db, iat=self.cxn.time.now())
    # Edit the account
        new_account = AuthAccount(mat=self.cxn.time.now(), caps=caps, pw_hash=client_pw_hash and await PBKDF2(client_pw_hash, account.salt))
        if new_account.mat < account.mat: raise OutOfDate()
        return await new_account.update(db)


    @DB.ro()
    async def _auto_login_precheck(self, client_id_token):
        ''' The user gave us a ClientID and they want an automatic login.
        Before bothering the master database, make sure it passes basic sanity checks.
        '''
        client = await AuthClient.select_one(where='id=%s', values=(hashlib.sha256(client_id_token).digest()[:8], ), record=True)
        return client and client.remember_me and client


    @DB.rw()
    async def _auto_login_touch(self, client):
        ''' Update account_id, lru
        '''
        client = await AuthClient.select_one(where='id=%s', values=(client.id, ), record=True)
        

    async def auto_login(self, client_id_token):
        ''' The user gave us a ClientID and they want an automatic login.
        '''
        if not (wstok:=self._auto_login_precheck(client_id_token)): return None
        await self._auto_login_touch(wstok)
        return wstok


    async def account_from_ws_token(self, ws_token):
        ''' Decode the ws_token and see if a login is allowed
        '''
    

