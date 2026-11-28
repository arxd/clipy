# Author: Sonnet 5.5
import asyncio, json, re, time, pytest
from contextlib import asynccontextmanager
from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError
from libclipy.core.config import local_root
from libclipy.core.venv import Venv
from ._test_ws import server, MockServer    # noqa: F401  `server` is the module-scoped fixture
from . import ws_url, server_blobs

# Talks to the server with a bare websocket and no client logic, so each test decides exactly what goes over the wire.

pytestmark = pytest.mark.asyncio(loop_scope='module')

__venv__ = Venv('libclipy.cli_testing::test', req='psycopg[binary,pool] aiohttp cryptography')


@MockServer.handler('raw_files', max_blobs=2, max_size=1000, exts=['txt'])
async def raw_files_handler(cxn, *, blobs, **_):
    for b in blobs: b['path'].unlink()
    return {'n': len(blobs)}


@asynccontextmanager
async def raw(token):
    async with ClientSession() as session, session.ws_connect(ws_url.v, protocols=('v0', token)) as ws:
        assert (await ws.receive_json())['cmd'] == 'account'
        yield ws


async def recv(ws):
    return await asyncio.wait_for(ws.receive_json(), 3)


async def closed_by_server(ws):
    ''' Wait for the server to close the connection and return the close code '''
    while True:
        msg = await asyncio.wait_for(ws.receive(), 3)
        if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR): return ws.close_code


async def until(cond, timeout=5):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, 'timed out waiting for the condition'
        await asyncio.sleep(0.02)


def users(server): return {c.account.id for c in server.cxns.values()}


# ---- handshake -------------------------------------------------------------------------------------------

async def test_a_plain_get_is_404(server):
    async with ClientSession() as s, s.get(ws_url.v.replace('ws://', 'http://')) as r:
        assert r.status == 404


@pytest.mark.parametrize('protocols', [('v1', 'bob'), ('v0',), ()])
async def test_a_bad_protocol_header_is_400(server, protocols):
    async with ClientSession() as s:
        with pytest.raises(WSServerHandshakeError) as e:
            await s.ws_connect(ws_url.v, protocols=protocols)
        assert e.value.status == 400


async def test_a_bad_token_gets_4401_and_no_user_message(server):
    async with ClientSession() as s, s.ws_connect(ws_url.v, protocols=('v0', 'bad')) as ws:
        msg = await asyncio.wait_for(ws.receive(), 3)
        assert (msg.type, msg.data) == (WSMsgType.CLOSE, 4401)


# ---- messages the server must refuse -----------------------------------------------------------------------
# The 'test' handler allows 2 blobs and 100 bytes in total.

BAD_MESSAGES = {
    'invalid json': 'not json',
    'json array': '[]',
    'json number': '1',
    'json null': 'null',
    'json string': '"x"',
    'cmd is a list': {'cmd': []},
    'negative blob size': {'cmd': 'test', 'blobs': [{'size': -1}]},
    'sizes that sum to less than the limit': {'cmd': 'test', 'blobs': [{'size': 10**9}, {'size': -10**9 + 50}]},
    'blob without a size': {'cmd': 'test', 'blobs': [{}]},
    'string size': {'cmd': 'test', 'blobs': [{'size': '5'}]},
    'null size': {'cmd': 'test', 'blobs': [{'size': None}]},
    'blobs is a string': {'cmd': 'test', 'blobs': 'ab'},
    'blobs is a number': {'cmd': 'test', 'blobs': 5},
    'blobs is null': {'cmd': 'test', 'blobs': None},
    'blob is a number': {'cmd': 'test', 'blobs': [1]},
    'too many blobs': {'cmd': 'test', 'blobs': [{'size': 1}] * 3},
    'too many bytes': {'cmd': 'test', 'blobs': [{'size': 50}, {'size': 51}]},
}

@pytest.mark.parametrize('label', list(BAD_MESSAGES))
async def test_a_bad_message_closes_only_that_connection(server, label):
    token, msg = 'u_' + re.sub(r'\W+', '_', label), BAD_MESSAGES[label]
    async with raw('1') as ws:
        await ws.send_str(msg if isinstance(msg, str) else json.dumps(msg))
        assert await closed_by_server(ws) == 1001
    await until(lambda: token not in users(server))        # the server dropped it ...
    async with raw('1') as ws:                            # ... and still serves everyone else
        await ws.send_json({'cmd': 'ping', 'x': 1})
        assert (await recv(ws))['x'] == 1


async def test_a_float_blob_size_is_rejected(server):
    async with raw('1') as ws:
        await ws.send_json({'cmd': 'test', 'blobs': [{'size': 1.5}]})
        assert await closed_by_server(ws) == 1001


@pytest.mark.parametrize('ext', ['py', '../x', 'a/b', 'TXT', '', 5, None])   # 'raw_files' only allows 'txt'
async def test_a_disallowed_ext_closes_the_connection(server, ext):
    async with raw('1') as ws:
        await ws.send_json({'cmd': 'raw_files', 'blobs': [{'size': 1, 'ext': ext}]})
        assert await closed_by_server(ws) == 1001


# ---- blob uploads ----------------------------------------------------------------------------------------

async def test_a_binary_frame_without_a_message_closes(server):
    async with raw('1') as ws:
        await ws.send_bytes(b'x')
        assert await closed_by_server(ws) == 1001


async def test_a_blob_longer_than_declared_closes(server):
    async with raw('1') as ws:
        await ws.send_json({'cmd': 'test', 'blobs': [{'size': 2}]})
        await ws.send_bytes(b'abc')
        assert await closed_by_server(ws) == 1001


async def test_a_second_blob_message_while_one_is_pending_closes(server):
    async with raw('1') as ws:
        msg = {'cmd': 'test', 'blobs': [{'size': 5}]}
        await ws.send_json(msg)
        await ws.send_json(msg)
        assert await closed_by_server(ws) == 1001


async def test_a_plain_message_is_answered_while_a_blob_upload_is_pending(server):
    async with raw('1') as ws:
        await ws.send_json({'cmd': 'test', 'x': 'blob', 'seq': 1, 'blobs': [{'size': 3}]})
        await ws.send_json({'cmd': 'ping', 'x': 'plain', 'seq': 2})
        r = await recv(ws)
        assert (r['x'], r['reply']) == ('plain', 2)        # answered before the blob has arrived
        await ws.send_bytes(b'abc')
        r = await recv(ws)
        assert (r['x'], r['reply'], r['blob_str']) == ('blob', 1, 'abc')


@pytest.mark.xfail(strict=True, reason='a disconnect mid-upload leaves the partial file (and an open handle): see the FIXME in CxnBase.ws_handler')
async def test_a_disconnect_mid_upload_leaves_no_partial_file(server):
    blobs_dir = local_root.v / server_blobs.v
    before = set(blobs_dir.iterdir())
    async with raw('1') as ws:
        await ws.send_json({'cmd': 'raw_files', 'blobs': [{'size': 5, 'ext': 'txt'}]})
        await ws.send_bytes(b'ab')
        await asyncio.sleep(0.2)                           # let the server write the first bytes
    await until(lambda: 1 not in users(server))
    assert set(blobs_dir.iterdir()) == before


# ---- identity ---------------------------------------------------------------------------------------------

async def test_the_client_cannot_choose_the_servers_task_id(server):
    async with raw('1') as ws:
        cxn = next(c for c in server.cxns.values() if c.account.id == 1)
        await ws.send_json({'cmd': 'ping', 'seq': 7, '_task_id': 99, 'reply': 3})
        r = await recv(ws)
        assert r['reply'] == 7 and '_task_id' not in r     # the client's `seq` is what the reply answers; the rest is ignored
        await until(lambda: not cxn.tasks)                 # the handler cleaned up under the server's own task id
