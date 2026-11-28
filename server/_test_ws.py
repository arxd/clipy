import asyncio, pytest, pytest_asyncio, unittest, tempfile
from pathlib import Path
from contextlib import asynccontextmanager
from aiohttp import WSServerHandshakeError
from .ws_server import WSServer
from .ws_client import WSClient
from .auth import Caps, AuthAccount
from . import ws_url, server_blobs, client_blobs, BlobError, ConnectionClosed, Unauthorized
from libclipy.core.config import local_root
from libclipy.core.venv import Venv

__venv__ = Venv('libclipy.cli_testing::test', req='psycopg[binary,pool] aiohttp cryptography')

class MockAccount(AuthAccount):
    def __init__(self, *, id, caps):
        self.id = id
        self.caps = Caps(caps)


class MockAuth():
    async def account_from_ws_token(self, token):
        if token == 'bad': return None
        parts = token.split('-')
        return MockAccount(id=int(parts[0]), caps=' '.join(parts[1:]))


class MockServer(WSServer):
    handlers = dict(WSServer.handlers)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.msgs = []


class HandlerError(Exception): pass

@MockServer.handler('garbage')
async def garbage_handler(cxn, **_): await cxn.ws.send_str('not json')

@MockServer.handler('raise')
async def raise_handler(cxn, *, msg, **_):
    cxn.log(f"Raise: {msg}")
    raise HandlerError(msg)

@MockServer.handler('test', max_blobs=2, max_size=100)
async def handler_test(cxn, **msg):
    cxn.server.msgs.append(msg)
    del msg['_task_id']
    if 'blobs' in msg:
        msg['blob_str'] = ' '.join(b['path'].decode('utf8') for b in msg['blobs'])
        del msg['blobs']
    return msg



@asynccontextmanager
async def _server():
    with tempfile.TemporaryDirectory() as tmp_dir:
        local_root.v = Path(tmp_dir)
        server = MockServer(auth=MockAuth())
        port = await server.start()
        ws_url.v = f'ws://127.0.0.1:{port}/ws'
        try:
            yield server
        finally:
            await server.close()


@pytest_asyncio.fixture(scope='module', loop_scope="module")
async def server():
    async with _server() as server: yield server


@pytest.mark.asyncio(loop_scope="module")
async def test_auth_fail(server):
   with pytest.raises(Unauthorized):
    async with WSClient('bad'): pass


@pytest.mark.asyncio(loop_scope="module")
async def test_ping(server):
    async with WSClient('1') as client:
        assert(await client.send(x=33, cmd='test') == 1)
        assert(await client.call(x=33, cmd='test') == dict(x=33, cmd='test', seq=3, reply=2))


@pytest.mark.asyncio(loop_scope="module")
async def test_blob_bytesio(server):
    async with WSClient('1') as client:
        x = await client.call(blobs=[{'path':b'1234', 'size':4}, {'path':b'56789', 'size':5}], cmd='test')
        assert(x['blob_str'] == '1234 56789')


class TestServerSideErrors(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._server = _server()
        self.server = await self._server.__aenter__()


    async def asyncTearDown(self):
        await self._server.__aexit__(None, None, None)


    def assertServerRaised(self, cm, exc):
        for r in cm.records:
            if 'error' not in r.tags: continue
            e = r.obj.get('exc') if isinstance(r.obj, dict) else r.obj
            if isinstance(e, exc): return r.msg
        raise ValueError(f"{exc} not raised")


    async def test_blob_error_count(self):
        async with WSClient('1') as client:
            with self.assertLogs('ws', level='DEBUG') as cm, self.assertRaises(ConnectionClosed):
                await client.call(blobs=[{'path':b'1234'}, {'path':b'5678'}, {'path':b'5678'}], cmd='test')
            assert('3 > 2' in self.assertServerRaised(cm, BlobError))


    async def test_blob_error_size(self):
        async with WSClient('1') as client:
            with self.assertLogs('ws', level='DEBUG') as cm, self.assertRaises(ConnectionClosed):
                await client.call(blobs=[{'path':b'1', 'size':50}, {'path':b'5', 'size':51}], cmd='test')
            assert('101 > 100' in self.assertServerRaised(cm, BlobError))
            

    async def test_handler_raises(self):
        async with WSClient('1') as client:
            with self.assertLogs('ws', level='DEBUG') as cm:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(client.call(cmd='raise', msg='hello'), timeout=0.2)
            for r in cm.records: print(r, r.tags)#print(cm.records)
            msg = self.assertServerRaised(cm, HandlerError)
            assert('hello' in msg)



@pytest.mark.asyncio(loop_scope="module")
async def test_client_survives_bad_frame(server):
    import json
    async with WSClient('1') as client:
        with pytest.raises(json.JSONDecodeError):
            await client.call(cmd='garbage')
