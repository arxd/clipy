# Author: Sonnet 5.5
import asyncio, hashlib, json, pathlib, subprocess, sys, time, pytest, pytest_asyncio
from cli import project_root
from libclipy.core.venv import Venv
from libclipy.cli_testing import setup
from libclipy.core.config import local_root
from aiohttp import web
from playwright.async_api import async_playwright
from ._test_ws import server, MockServer, MockAuth    # noqa: F401  `server` is the module-scoped fixture
from .ws_client import WSClient
from .ws_server import WSServer
from . import max_msg_size, ws_url

pytestmark = pytest.mark.asyncio(loop_scope='module')

__venv__ = Venv('libclipy.cli_testing::test', req='psycopg[binary,pool] aiohttp cryptography playwright')

@setup
def chromium():
    subprocess.run([sys.executable, '-m', 'playwright', 'install', 'chromium'], check=True)

JS_DIR = project_root/'web'/'lib'/'api'
MAX = 4 * 1024 * 1024                                   # the chunk size ws_client.js hard-codes (test_big_blobs... checks it matches the server)

# The page every test runs in.  The helpers keep the snippets in the tests short.
INDEX = '''<script type="module">
import {Api} from './api.js'
import {WSClient} from './ws_client.js'
Object.assign(window, {Api, WSClient})
Math.random = () => 0.5                                 // no backoff jitter: sleeps are exactly 1, 2, 4 ... s
window.sleep = ms => new Promise(r => setTimeout(r, ms))
window.bytes = s => new TextEncoder().encode(s)
window.pattern = n => new Uint8Array(n).map((_, i) => i % 251)
window.same = async (blob, n) => { const a = new Uint8Array(await blob.arrayBuffer()); return a.length === n && a.every((v, i) => v === i % 251) }
window.attempt = async f => { try { return {ok: await f()} } catch (e) { return {err: e.constructor.name, code: e.code} } }
window.settle = (u, ms = 3000) => Promise.race([u.online().catch(() => {}), sleep(ms)])
window.waitFor = (u, state, ms = 3000) => Promise.race([(async () => { for await (const s of u.states()) if (s === state) return s })(), sleep(ms).then(() => 'timeout')])
</script>'''

def pattern(n): return (bytes(range(251)) * (n // 251 + 1))[:n]     # same bytes as the JS pattern()


# Server-side handlers for the tests below (the 'test', 'raise' and 'garbage' handlers come from _test_ws)
hang_log = []                                           # what the 'hang' handler saw, in order

@MockServer.handler('big', max_blobs=5, max_size=32 * 1024 * 1024)
async def big_handler(cxn, *, blobs, **_):
    return {'sha': [hashlib.sha256(b['path']).hexdigest() for b in blobs]}


@MockServer.handler('echo_blobs', max_blobs=5, max_size=32 * 1024 * 1024)
async def echo_blobs_handler(cxn, *, blobs, **_):
    return {'blobs': [{'path': b['path'], 'size': len(b['path'])} for b in blobs]}


@MockServer.handler('send_file')
async def send_file_handler(cxn, *, n, **_):             # replies with a blob that lives in a file, which takes the other branch of _send_path
    path = local_root.v / 'outgoing' / f'{n}.bin'
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(pattern(n))
    return {'blobs': [{'path': path, 'size': n}]}


@MockServer.handler('files', max_blobs=1, max_size=1000, exts=['txt'])
async def files_handler(cxn, *, blobs, **_):
    path = blobs[0]['path']
    try: return {'suffix': path.suffix, 'text': path.read_text()}
    finally: path.unlink()


@MockServer.handler('push')
async def push_handler(cxn, *, n, **_):
    await cxn.send(cmd='event', n=n)                    # unsolicited: it has no `reply`, and the handler itself returns nothing


@MockServer.handler('hang')
async def hang_handler(cxn, **_):
    hang_log.append('started')
    try: await asyncio.sleep(3600)
    except asyncio.CancelledError: hang_log.append('cancelled'); raise


@MockServer.handler('revoke')
async def revoke_handler(cxn, **_):
    await cxn.ws.close(code=4401, message=b'revoked')


# A misbehaving server, to see what the client does with it
@MockServer.handler('stray_binary')
async def stray_binary_handler(cxn, **_):
    await cxn.ws.send_bytes(b'x')


@MockServer.handler('overflow')
async def overflow_handler(cxn, *, seq, **_):
    await cxn.ws.send_str(json.dumps({'reply': seq, 'blobs': [{'size': 2}]}))
    await cxn.ws.send_bytes(b'abc')


@pytest_asyncio.fixture(scope='module', loop_scope='module')
async def static():
    ''' Serve the JS over real http from loopback, as the browser would see it in production '''
    async def index(_): return web.Response(text=INDEX, content_type='text/html')
    app = web.Application()
    app.router.add_get('/index.html', index)
    app.router.add_static('/', JS_DIR)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', 0).start()
    yield f'http://127.0.0.1:{runner.addresses[0][1]}'
    await runner.cleanup()


@pytest_asyncio.fixture(scope='module', loop_scope='module')
async def browser():
    async with async_playwright() as p:
        browser = await p.chromium.launch()            # channel='chrome' would use an installed Chrome
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope='module')
async def new_page(browser, server, static):
    ''' A factory for pages, each in a fresh context (isolated browser state). Tests that need several users call it more than once '''
    contexts, errors = [], []
    async def make():
        ctx = await browser.new_context()
        contexts.append(ctx)
        page = await ctx.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        await page.goto(static + '/index.html')
        return page
    yield make
    for ctx in contexts: await ctx.close()
    assert not errors, errors                          # an uncaught error in a page fails the test


@pytest_asyncio.fixture(loop_scope='module')
async def page(new_page):
    return await new_page()


async def js(page, code, *args):
    return await asyncio.wait_for(page.evaluate(code, list(args)), 15)   # a hung call fails instead of hanging the run


async def until(cond, timeout=5):
    ''' Poll a Python-side condition (the server's state) until it holds '''
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, 'timed out waiting for the condition'
        await asyncio.sleep(0.02)


def users(server): return {c.account.id for c in server.cxns.values()}


# ---- Api: connecting, calling, JSON -------------------------------------------------------------------

async def test_online_and_ping(page):
    r = await js(page, '''async ([url]) => {
        const u = new Api(url, '1'); await u.online()
        return {account: u.client.account, x: (await u.ping({x: 5})).x}
    }''', ws_url.v)
    assert r == {'account': {'id': 'rcf64ei83737j', 'caps':[]}, 'x': 5}


async def test_json_roundtrip(page):
    x = {'nested': [1, 2.5, {'k': None, 't': True}], 'text': 'quote " backslash \\ 日本語 😀', 'empty': ''}
    r = await js(page, '''async ([url, x]) => {
        const u = new Api(url, '1'); await u.online()
        return (await u.ping({x})).x
    }''', ws_url.v, x)
    assert r == x


async def test_many_concurrent_calls_are_matched_to_their_replies(page, server):
    r = await js(page, '''async ([url, n]) => {
        const c = await WSClient.connect(url, '2')
        const rs = await Promise.all(Array.from({length: n}, (_, i) => c.call({cmd: 'ping', x: i})))
        return rs.every((r, i) => r.x === i)
    }''', ws_url.v, 500)
    assert r is True
    cxn = next(c for c in server.cxns.values() if c.account.id == 2)
    await until(lambda: not cxn.tasks)                 # every handler task cleaned up after itself


async def test_unsolicited_messages_reach_wait(page):
    r = await js(page, '''async ([url]) => {
        const c = await WSClient.connect(url, '1')
        const w = c.wait('event')
        c.send({cmd: 'push', n: 7})
        const m = await w
        return [m.n, 'reply' in m]
    }''', ws_url.v)
    assert r == [7, False]


@pytest.mark.parametrize('cmd', ['raise', 'no_such_cmd'])
async def test_handler_failure_gives_no_reply_but_the_connection_survives(page, cmd):
    # Documents the current behaviour: the server never sends an error reply, so the caller just waits
    r = await js(page, '''async ([url, cmd]) => {
        const c = await WSClient.connect(url, '1')
        const first = await Promise.race([c.call({cmd, msg: 'boom'}).then(() => 'reply', () => 'closed'), sleep(300).then(() => 'silence')])
        return [first, (await c.call({cmd: 'ping', x: 1})).x]
    }''', ws_url.v, cmd)
    assert r == ['silence', 1]


# ---- blobs, both directions ---------------------------------------------------------------------------

@pytest.mark.parametrize('parts, expected', [(['1234', '56789'], '1234 56789'), (['', 'abc'], ' abc')])
async def test_small_blobs(page, parts, expected):
    r = await js(page, '''async ([url, parts]) => {
        const u = new Api(url, '1'); await u.online()
        return (await u.call({cmd: 'test', blobs: parts.map(s => ({data: bytes(s)}))})).blob_str
    }''', ws_url.v, parts)
    assert r == expected


@pytest.mark.parametrize('kind', ['Uint8Array', 'ArrayBuffer', 'Blob'])
async def test_blob_data_types(page, kind):
    r = await js(page, '''async ([url, kind]) => {
        const make = {Uint8Array: s => bytes(s), ArrayBuffer: s => bytes(s).buffer, Blob: s => new Blob([s])}[kind]
        const c = await WSClient.connect(url, '1')
        return (await c.call({cmd: 'test', blobs: [{data: make('abc')}, {data: make('de')}]})).blob_str
    }''', ws_url.v, kind)
    assert r == 'abc de'


async def test_big_blobs_around_the_chunk_size(page):
    MAX = max_msg_size.v
    assert MAX == 4 * 1024 * 1024, 'update MAX in ws_client.js' # FIXME : sync these?
    sizes = [0, MAX - 1, MAX, MAX + 1, 2 * MAX + 1]
    r = await js(page, '''async ([url, sizes]) => {
        const c = await WSClient.connect(url, '1')
        return await c.call({cmd: 'big', blobs: sizes.map(n => ({data: pattern(n)}))})
    }''', ws_url.v, sizes)
    assert r['sha'] == [hashlib.sha256(pattern(n)).hexdigest() for n in sizes]


async def test_concurrent_blob_calls_do_not_interleave(page):
    r = await js(page, '''async ([url]) => {
        const c = await WSClient.connect(url, '1')
        const blobs = (x, s) => c.call({cmd: 'test', x, blobs: [{data: bytes(s)}, {data: bytes(s + s)}]})
        const rs = await Promise.all([blobs(1, 'a'), blobs(2, 'bb'), c.call({cmd: 'ping', x: 3}), blobs(4, 'ccc')])
        return rs.map(r => [r.x, r.blob_str ?? null])
    }''', ws_url.v)
    assert r == [[1, 'a aa'], [2, 'bb bbbb'], [3, None], [4, 'ccc cccccc']]


async def test_server_sends_blobs(page):
    sizes = [0, MAX - 1, MAX, MAX + 1, 2 * MAX + 1]
    r = await js(page, '''async ([url, sizes]) => {
        const c = await WSClient.connect(url, '1')
        const reply = await c.call({cmd: 'echo_blobs', blobs: sizes.map(n => ({data: pattern(n)}))})
        return await Promise.all(reply.blobs.map(async (b, i) => [b.size, await same(b.data, sizes[i])]))
    }''', ws_url.v, sizes)
    assert r == [[n, True] for n in sizes]


@pytest.mark.parametrize('n', [0, 1000, MAX - 1,
    pytest.param(MAX, marks=pytest.mark.xfail(strict=True, reason='CxnBase._send_path sends an extra empty frame after a file whose size is an exact multiple of max_msg_size')),
    MAX + 1])
async def test_server_sends_a_blob_from_a_file(page, n):
    r = await js(page, '''async ([url, n]) => {
        const c = await WSClient.connect(url, '1')
        const b = (await c.call({cmd: 'send_file', n})).blobs[0]
        await sleep(100)                                      // a stray extra frame would have closed the connection by now
        return {size: b.size, same: await same(b.data, n), open: c.ws.readyState === 1}
    }''', ws_url.v, n)
    assert r == {'size': n, 'same': True, 'open': True}


@pytest.mark.parametrize('ext, ok', [('txt', True), ('py', False), (None, False)])
async def test_file_blob_with_sync(page, ext, ok):
    r = await js(page, '''async ([url, ext]) => attempt(async () => {
        const c = await WSClient.connect(url, '1')
        return await c.call({cmd: 'files', blobs: [{data: bytes('hello'), ext, sync: true}]})
    })''', ws_url.v, ext)
    if ok: assert (r['ok']['suffix'], r['ok']['text']) == ('.txt', 'hello')
    else: assert r['err'] == 'WSClosed'        # the server rejects an extension that isn't allowed


@pytest.mark.parametrize('sizes', [[1, 1, 1], [50, 51]])   # 'test' allows 2 blobs and 100 bytes in total
async def test_blob_limits_close_the_connection(page, sizes):
    r = await js(page, '''async ([url, sizes]) => attempt(async () => {
        const c = await WSClient.connect(url, '1')
        return await c.call({cmd: 'test', blobs: sizes.map(n => ({data: new Uint8Array(n)}))})
    })''', ws_url.v, sizes)
    assert r == {'err': 'WSClosed', 'code': 1001}


async def test_oversized_message_closes_the_connection(page):
    r = await js(page, '''async ([url, n]) => attempt(async () => {
        const c = await WSClient.connect(url, '1')
        return await c.call({cmd: 'ping', x: 'a'.repeat(n)})
    })''', ws_url.v, MAX)
    assert r == {'err': 'WSClosed', 'code': 1009}      # 1009: message too big


@pytest.mark.parametrize('cmd', ['garbage', 'stray_binary', 'overflow'])
async def test_client_closes_on_a_protocol_violation_from_the_server(page, cmd):
    r = await js(page, '''async ([url, cmd]) => attempt(async () => {
        const c = await WSClient.connect(url, '1')
        return await c.call({cmd})
    })''', ws_url.v, cmd)
    assert r['err'] == 'WSClosed'


# ---- tokens and logging out -----------------------------------------------------------------------------

async def test_bad_token_logs_out(page):          # needs the server to close with 4401 after the upgrade
    state = await js(page, '''async ([url]) => { const u = new Api(url, 'bad'); await settle(u); return u.state }''', ws_url.v)
    assert state == 'logout'


async def test_bad_token_is_not_retried(page, server, monkeypatch):
    calls = []
    orig = server.auth.account_from_ws_token
    monkeypatch.setattr(server.auth, 'account_from_ws_token', lambda token: (calls.append(token), orig(token))[1])
    state = await js(page, '''async ([url]) => { const u = new Api(url, 'bad'); await settle(u); await sleep(1500); return u.state }''', ws_url.v)
    assert (state, calls) == ('logout', ['bad'])       # the first retry would have come after 1 s


@pytest.mark.parametrize('token', ['1/admin', '', 'a=b', 'a,b', 'a b', 'é'])
async def test_malformed_token_never_connects(page, server, monkeypatch, token):   # a browser refuses it as a subprotocol
    calls = []
    monkeypatch.setattr(server.auth, 'account_from_ws_token', lambda t: calls.append(t))
    state = await js(page, '''async ([url, token]) => { const u = new Api(url, token); await settle(u); return u.state }''', ws_url.v, token)
    assert (state, calls) == ('logout', [])



async def test_token_revoked_mid_session_logs_out(page):
    state = await js(page, '''async ([url]) => {
        const u = new Api(url, '1'); await u.online()
        u.call({cmd: 'revoke'}).catch(() => {})
        return await waitFor(u, 'logout')
    }''', ws_url.v)
    assert state == 'logout'


async def test_logout_closes_the_server_side_connection(page, server):
    await js(page, '''async ([url]) => {
        window.u = new Api(url, '3'); await u.online()
        window.seen = []; (async () => { for await (const s of u.states()) seen.push(s) })()
    }''', ws_url.v)
    assert 3 in users(server)
    await page.evaluate('u.logout()')
    await until(lambda: 3 not in users(server))
    assert await page.evaluate('seen') == ['online', 'logout']
    assert await page.evaluate("u.ping({x: 1}).then(() => 'ok', e => e.message)") == 'not online (logout)'


# ---- Api: state listeners (what a Preact component would use) -------------------------------------------

async def test_state_listeners_are_independent_and_abortable(page):
    r = await js(page, '''async ([url]) => {
        const u = new Api(url, '1'); await u.online()
        const listen = signal => { const seen = []; return {seen, done: (async () => { for await (const s of u.states(signal)) seen.push(s) })()} }
        const ac = new AbortController()
        const a = listen(ac.signal), b = listen(), c = listen()
        await sleep(50)                                       // all three are now parked, waiting for the next change
        ac.abort()                                            // a component unmounting
        const aborted = await Promise.race([a.done.then(() => 'ended'), sleep(1000).then(() => 'hung')])
        u.logout()
        await Promise.all([b.done, c.done])
        return {aborted, a: a.seen, b: b.seen, c: c.seen}
    }''', ws_url.v)
    assert r == {'aborted': 'ended', 'a': ['online'], 'b': ['online', 'logout'], 'c': ['online', 'logout']}


# ---- the server going away, and coming back ---------------------------------------------------------------

async def test_reconnects_after_server_restart(page):
    hang_log.clear()
    old = MockServer(auth=MockAuth())
    port = await old.start()
    await js(page, '''async ([url]) => {
        window.u = new Api(url, '1'); window.seen = []
        ;(async () => { for await (const s of u.states()) seen.push(s) })()
        await u.online()
        window.inflight = u.call({cmd: 'hang'}).catch(e => ({name: e.constructor.name, code: e.code}))
    }''', f'ws://127.0.0.1:{port}/ws')
    await until(lambda: 'started' in hang_log)            # the call is now running on the server
    await old.close()
    await page.wait_for_function("u.state === 'offline'")
    assert await page.evaluate('inflight') == {'name': 'WSClosed', 'code': 1001}    # a call in flight fails; it is not retried
    assert await page.evaluate("u.ping({x: 1}).then(() => 'ok', e => e.message)") == 'not online (offline)'
    new = MockServer(auth=MockAuth(), port=port)
    await new.start()
    try:
        await page.wait_for_function("u.state === 'online'", timeout=10_000)
        assert (await page.evaluate('u.ping({x: 2})'))['x'] == 2
        assert await page.evaluate('seen') == ['connecting', 'online', 'offline', 'online']
    finally: await new.close()


async def test_retries_back_off(page):
    hits = []
    async def hit(reader, writer):                         # accepts, then hangs up: every attempt fails like a dead route
        hits.append(time.monotonic())
        writer.close()
    dead = await asyncio.start_server(hit, '127.0.0.1', 0)
    port = dead.sockets[0].getsockname()[1]
    try:
        await js(page, '''async ([url]) => { window.u = new Api(url, '1') }''', f'ws://127.0.0.1:{port}/ws')
        await asyncio.sleep(4.5)
        assert len(hits) == 3, hits                        # attempts at about 0, 1 and 3 s; the next one waits 4 s more
        gaps = [b - a for a, b in zip(hits, hits[1:])]
        assert 0.9 < gaps[0] < 1.5 and 1.9 < gaps[1] < 2.6, gaps
        assert await page.evaluate('u.state') == 'offline'
    finally:
        dead.close()
        await dead.wait_closed()


# ---- what the server does when a browser goes away ------------------------------------------------------

async def test_closing_the_page_cancels_running_handlers(new_page, server):
    hang_log.clear()
    page = await new_page()
    await js(page, '''async ([url]) => { const c = await WSClient.connect(url, '4'); c.call({cmd: 'hang'}).catch(() => {}) }''', ws_url.v)
    await until(lambda: 'started' in hang_log)
    assert 4 in users(server)
    await page.close()
    await until(lambda: 'cancelled' in hang_log)
    await until(lambda: 4 not in users(server))


async def test_two_users_are_independent(new_page):
    a, b = await new_page(), await new_page()
    async def run(page, name, x):
        return await js(page, '''async ([url, name, x]) => {
            const u = new Api(url, name); await u.online()
            return [u.client.account.id, (await u.ping({x})).x]
        }''', ws_url.v, name, x)
    assert await asyncio.gather(run(a, '6', 1), run(b, '1', 2)) == [['zybytxhtq53m6', 1], ['rcf64ei83737j', 2]]
