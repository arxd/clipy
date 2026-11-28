import asyncio, json, logging, random, hashlib
from aiohttp import ClientSession, WSMsgType
from .connection import CxnBase
from libclipy.core.config import local_root
from . import protocol, max_msg_size, ws_url, client_blobs, client_salt, ConnectionClosed, Unauthorized

def client_hash(password):
    ''' Hash a plaintext password before sending it to the server '''
    return hashlib.sha256((password + client_salt.v).encode()).hexdigest()



class WSClient(CxnBase):

    def __init__(self, token=''):
        super().__init__()
        self.token = token
        self.log = logging.getLogger('ws.client')
        self.ws = None
        self.account = None
        (local_root.v / client_blobs.v).mkdir(parents=True, exist_ok=True)


    async def __aenter__(self):
        self._session = ClientSession()
        self._queue = asyncio.Queue()
        self._futures = {}
        try:
            self.ws = await self._session.ws_connect(ws_url.v, protocols=(protocol.v, self.token), max_msg_size=max_msg_size.v)
            msg = await self.ws.receive()
            if msg.type == WSMsgType.CLOSED or msg.type == WSMsgType.CLOSE: raise Unauthorized(f'{msg.extra}: {msg.data}')
            self.account = json.loads(msg.data)['account']
            self.log(f"Connected to {ws_url.v}", obj=self.account)
        except BaseException:
            await self._close_ws()
            raise
        self._ws_handler = asyncio.create_task(self.ws_handler())
        self._msg_handler = asyncio.create_task(self.msg_handler())
        return self


    async def _close_ws(self):
        if self.ws is not None: await self.ws.close()
        self.ws = None
        await self._session.close()


    async def __aexit__(self, *_):
        await self._close_ws()
    # Cancel the ws_handler and it will queue an exception
        self._ws_handler.cancel()
    # Now wait for the msg_handler to kill the futures and exit
        await self._msg_handler


    async def call(self, **msg):
        ''' Send a message and return the server's response
        '''
        self._seq += 1
        future = self.wait_for(seq := self._seq)
        await self.send(seq=seq, **msg)
        return await future


    async def wait_for(self, match):
        f = asyncio.get_running_loop().create_future()
        self._futures.setdefault(match, [])
        self._futures[match].append(f)
        return await f


    def max_size_blobs_exts(self, _):
        return 1073741823, 1073741823, None # Trust the server


    def get_blob_path(self):
        return local_root.v / client_blobs.v / random.randbytes(16).hex()


    async def ws_handler(self):
        try:
            await super().ws_handler()
            self._queue.put_nowait(ConnectionClosed('remote'))
        except asyncio.CancelledError:
            self._queue.put_nowait(ConnectionClosed('local'))
            raise
        except Exception as e:
            self.log(f"Message error: {e!r}", tags=['error'], obj=e)
            self._queue.put_nowait(e)


    def dispatch(self, msg):
        self._queue.put_nowait(msg)


    async def msg_handler(self):
        while not isinstance(msg := await self._queue.get(), Exception):
            futures = set()
            for m in msg.get('reply', -1), msg.get('cmd',''):
                if m in self._futures: futures.update(self._futures.pop(m))
            for f in futures:
                if not f.done(): f.set_result(msg)
        futures = set(f for fs in self._futures.values() for f in fs if not f.done())
        if futures: self.log(f"Abort {len(futures)} futures", obj=msg, tags=['error'])
        for f in futures: f.set_exception(msg)
