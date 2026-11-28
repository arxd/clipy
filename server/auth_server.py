''' The /token endpoint: logging in, renewing and revoking tokens.

    POST   /token  {"user": "bob", "pw": sha256(password + PW_SALT), "remember": true}   log in
    POST   /token  {"token": "..."}   or an empty {} to use the cookie                    renew: a new token for an old one
    DELETE /token  (the token in the cookie, or an `Authorization: Bearer ...` header)    log out

    Both POSTs must be application/json, and both answer {"token", "expires_in", "user"} and set the HttpOnly cookie.

    A token is 32 random characters from [a-zA-Z0-9] that is also (hashed) a redis key linked to a user.  It travels
    in the response body, which is what cross-site and native clients keep in memory and hand to Api(); in an HttpOnly
    cookie, which is how a browser is remembered between visits and asks for its next token; and in the websocket
    subprotocol, which is what TokenAuth below checks.
'''
import asyncio, hashlib, hmac, ipaddress, json, re, secrets, string, time
from collections import namedtuple
from aiohttp import web
from .auth import Auth, User
from . import pw_salt

# Plain constants for now: move them to ConfigVars when they need to differ per deployment
SESSION_TTL = 12 * 3600                 # how long a token lives ...
REMEMBER_TTL = 30 * 86400               # ... without and with "remember me"; each renewal starts the clock again
MAX_SESSION = 90 * 86400                # but no chain of renewals outlives its login by more than this
GRACE = 60                              # a renewed token keeps working this long, in case the reply never arrived
MAX_ATTEMPTS, LOCKOUT = 5, 900          # login attempts per (network, user) before a 15 minute lockout
BIND_UA, BIND_IP = True, True           # a token is only good from the browser and network that got it ...
NET_BITS = {4: 24, 6: 48}               # ... where "network" is a /24 or /48 (use 32 and 128 for the exact address)
COOKIE_NAME, COOKIE_SECURE = 'token', True
ALLOWED_ORIGINS = set()                 # browser origins that may call this cross-origin, matched exactly

ALPHABET = string.ascii_letters + string.digits
TOKEN_RE = re.compile(r'[A-Za-z0-9]{32}')
HEX64_RE = re.compile(r'[0-9a-f]{64}')


DUMMY_SALT = secrets.token_bytes(16)


class Users:
    ''' A mock user table.  What the client sends is only stored after a slow salted hash of its own: it is as good as
        the password, so a leaked table of plain sha256(password + salt) would be a login for every user. '''
    def __init__(self): self.d = {}

    def add(self, name, password, caps=''):
        salt = secrets.token_bytes(16)
        self.d[name] = {'salt': salt, 'hash': kdf(client_hash(password), salt), 'caps': caps}

    def make(self, name):
        rec = self.d.get(name)
        return User(id=name, caps=rec['caps']) if rec else None

    def check(self, name, ch):
        ''' CPU bound, so run it in an executor.  An unknown user costs the same as a wrong password '''
        rec = self.d.get(name)
        same = hmac.compare_digest(kdf(ch, rec['salt'] if rec else DUMMY_SALT), rec['hash'] if rec else bytes(32))
        return bool(rec) and same


def who(req):
    ''' What a token is bound to: the browser (a hash of its user agent) and the network it came from '''
    try:
        ip = ipaddress.ip_address(req.remote)
        net = str(ipaddress.ip_network(f'{ip}/{NET_BITS[ip.version]}', strict=False))
    except ValueError: net = ''                         # no usable peer address, such as a unix socket
    return {'ua': hashlib.sha256(req.headers.get('User-Agent', '').encode()).hexdigest()[:16], 'net': net}


def token_key(token):
    return 'tok:' + hashlib.sha256(token.encode()).hexdigest()      # a copy of the store is not a set of usable tokens


Session = namedtuple('Session', 'token ttl remember user')


class Sessions:
    ''' Tokens in the store: sha256(token) -> {user, remember, login_at, ua, net} '''
    def __init__(self, store, users, clock=time.time):
        self.store, self.users, self.clock = store, users, clock

    def issue(self, user, remember, login_at, w):
        ttl = int(min(REMEMBER_TTL if remember else SESSION_TTL, login_at + MAX_SESSION - self.clock()))
        if ttl <= 0: return None
        token = ''.join(secrets.choice(ALPHABET) for _ in range(32))
        self.store.set(token_key(token), json.dumps({'user': user.id, 'remember': remember, 'login_at': login_at, **w}), ex=ttl)
        return Session(token, ttl, remember, user)

    def lookup(self, token, w=None):
        ''' The record for a token, or None.  Pass `w` (see who()) to also require the binding to match '''
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token): return None
        raw = self.store.get(token_key(token))
        rec = json.loads(raw) if raw else None
        if rec and w is not None and not ((not BIND_UA or rec['ua'] == w['ua']) and (not BIND_IP or rec['net'] == w['net'])): return None
        return rec

    def renew(self, old, w):
        rec = self.lookup(old, w)
        user = self.users.make(rec['user']) if rec else None            # a user who has been removed cannot renew
        session = self.issue(user, rec['remember'], rec['login_at'], w) if user else None    # keeps the original login time
        if session and self.store.ttl(token_key(old)) > GRACE: self.store.expire(token_key(old), GRACE)
        return session

    def revoke(self, token):
        if isinstance(token, str) and TOKEN_RE.fullmatch(token): self.store.delete(token_key(token))


class TokenAuth(Auth):
    ''' What WSServer uses to turn the token in the handshake into a User '''
    def __init__(self, sessions):
        super().__init__()
        self.sessions = sessions

    def user_from_token(self, token, req=None):         # pass the handshake's `req` to apply the same binding as /token
        rec = self.sessions.lookup(token, who(req) if req is not None else None)
        return self.sessions.users.make(rec['user']) if rec else None


def presented(req, body=None):
    ''' The token the caller sent: in the body, as a Bearer header (native and cross-site clients) or in the cookie '''
    auth = req.headers.get('Authorization', '')
    return (body or {}).get('token') or (auth[7:] if auth.startswith('Bearer ') else None) or req.cookies.get(COOKIE_NAME)


class AuthServer:
    def __init__(self, sessions, port=0):
        self.sessions, self.port = sessions, port
        self.app = web.Application()
        self.app.router.add_post('/token', self.post_token)
        self.app.router.add_delete('/token', self.delete_token)
        self.app.router.add_route('OPTIONS', '/token', self.options)


    def cors(self, req, resp):
        origin = req.headers.get('Origin')
        if origin in ALLOWED_ORIGINS:
            resp.headers.update({'Access-Control-Allow-Origin': origin, 'Access-Control-Allow-Credentials': 'true', 'Vary': 'Origin'})
        return resp


    def reply(self, req, data, status=200, headers=None):
        return self.cors(req, web.json_response(data, status=status, headers={'Cache-Control': 'no-store', **(headers or {})}))


    def issued(self, req, s):
        resp = self.reply(req, {'token': s.token, 'expires_in': s.ttl, 'user': s.user.client_info()})
        resp.set_cookie(COOKIE_NAME, s.token, max_age=s.ttl if s.remember else None, httponly=True, secure=COOKIE_SECURE, samesite='Lax', path='/')
        return resp


    async def options(self, req):
        headers = {'Access-Control-Allow-Methods': 'POST, DELETE', 'Access-Control-Allow-Headers': 'Content-Type, Authorization', 'Access-Control-Max-Age': '600'}
        return self.cors(req, web.Response(status=204, headers=headers))


    async def post_token(self, req):
        if req.content_type != 'application/json': return self.reply(req, {'error': 'send application/json'}, 415)
        try: body = json.loads(await req.text() or '{}')
        except ValueError: body = None
        if not isinstance(body, dict): return self.reply(req, {'error': 'bad request'}, 400)
        return await (self.login if 'user' in body else self.renew)(req, body, who(req))


    async def login(self, req, body, w):
        name, ch, remember = body.get('user'), body.get('pw'), bool(body.get('remember'))
        if not (isinstance(name, str) and 0 < len(name) <= 64 and isinstance(ch, str) and HEX64_RE.fullmatch(ch)):
            return self.reply(req, {'error': 'bad request'}, 400)
        key = f"attempts:{w['net']}:{name}"             # counted before the check, so a burst of parallel guesses cannot all slip through
        store = self.sessions.store
        if (n := store.incr(key)) == 1: store.expire(key, LOCKOUT)
        if n > MAX_ATTEMPTS: return self.reply(req, {'error': 'too many attempts'}, 429, {'Retry-After': str(max(store.ttl(key), 1))})
        if not await asyncio.get_running_loop().run_in_executor(None, self.sessions.users.check, name, ch):
            return self.reply(req, {'error': 'invalid credentials'}, 401)       # the same answer for a wrong password and an unknown user
        store.delete(key)
        user = self.sessions.users.make(name)           # made first: a user with bad caps must not leave a token behind
        return self.issued(req, self.sessions.issue(user, remember, self.sessions.clock(), w))


    async def renew(self, req, body, w):
        s = self.sessions.renew(presented(req, body), w)
        if s: return self.issued(req, s)
        resp = self.reply(req, {'error': 'invalid token'}, 401)
        resp.del_cookie(COOKIE_NAME, path='/')          # do not keep sending a token that is dead
        return resp


    async def delete_token(self, req):
        self.sessions.revoke(presented(req))
        resp = self.cors(req, web.Response(status=204, headers={'Cache-Control': 'no-store'}))
        resp.del_cookie(COOKIE_NAME, path='/')          # only the server can clear an HttpOnly cookie
        return resp
