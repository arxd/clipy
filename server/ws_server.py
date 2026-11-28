import logging, asyncio
from libclipy.core.config import local_root
from . import server_blobs, protocol, max_msg_size, Unauthorized
from aiohttp import web
from .connection import Cxn


class Handler():
    @classmethod
    def check_caps(self, user):
        if self.caps and self.caps not in user.caps: raise Unauthorized(f'{user.caps!r} not in {self.caps}')

    def __init__(self, cxn, msg):
        self.cxn = cxn
        self.msg = msg

    async def start(self):
        try:
            await self.handle()
        except asyncio.CancelledError:
            self.cxn.log(f"Task cancelled", obj=self.msg, tags=['error'])
            raise
        except Exception as e:
             self.cxn.log(f"Task error: {e}", obj={'msg':self.msg, 'exc':e}, tags=['error'])
        finally:
            del self.cxn.tasks[self.msg['_task_id']]

    async def handle(self): ...

    async def reply(self, **msg):
        if 'seq' in msg: del msg['seq']
        await self.cxn.send(reply=self.msg.get('seq',0), **msg)



class WSServer():                          
    handlers = {}

    @classmethod
    def handler(self, msg, *, max_blobs=0, max_size=0, rate_limit=0, log_obj=None, exts=[], caps=''):
        if log_obj is None: log_obj = lambda _:None
        caps = [x for x in caps.split(' ') if x]
        def _wrap(fn):
            assert(msg not in self.handlers), f"Msg {msg} already defined"
            async def _handle(s):
                if s.caps and s.caps not in s.cxn.account.caps: raise Unauthorized(f'{s.cxn.account.caps!r} not in {s.caps}')
                if (r:=await fn(s.cxn, **s.msg)) is not None:
                    await s.reply(**r)  
            self.handlers[msg] = fn if isinstance(fn, type) else type(f"{msg}Handler", (Handler,), {'handle':_handle, 'max_blobs':max_blobs, 'max_size':max_size, 'rate_limit':rate_limit, 'exts':exts, 'log_obj':log_obj, 'caps':caps})
            return fn
        return _wrap
    

    def __init__(self, *, auth=None, port=0):
        self.app = web.Application()
        self.app.router.add_get('/ws', self.ws_handler)
        self.log = logging.getLogger('ws')
        self.auth = auth
        self.port = port
        self.cxns = {}
        self._cxn_id = 0
        (local_root.v / server_blobs.v).mkdir(parents=True, exist_ok=True)

    
    def get_handler(self, msg):
        return self.handlers.get(msg.get('cmd','_unk'), self.handlers['_unk'])
    
    
    async def ws_handler(self, req):
        if "Upgrade" not in req.headers: raise web.HTTPNotFound()
    # Get the auth token and verify the protocol
        sec = [x.strip() for x in req.headers.get('Sec-WebSocket-Protocol','').split(',', 1)]
        if len(sec) != 2 or sec[0] != protocol.v:
            self.log(f"Bad Sec-WebSocket-Protocol: {sec[:1]!r}  need:{protocol.v}", tags=['error'])
            raise web.HTTPBadRequest()
    # Establish the websocket
        ws = web.WebSocketResponse(max_msg_size=max_msg_size.v, protocols=(sec[0],))
        await ws.prepare(req)
        self.log(f"Prepared {sec}")
    # Get the account
        if not (account := await self.auth.account_from_ws_token(sec[1])):
            self.log(f"Unauthorized: {sec[0]}", tags=['error'])
            await ws.close(code=4401, message=b'unauthorized')
            return ws
    # Register a Cxn object
        self._cxn_id += 1
        cxn = Cxn(server=self, ws=ws, cxn_id=self._cxn_id, account=account, log=self.log.derived(f'backend.server.{self._cxn_id}'))
        self.cxns[cxn.cxn_id] = cxn
    # Listen and clean up after
        try:
            await cxn.ws_handler()
        except Exception as e:
            cxn.log(f"ws_handler error: {e}", tags=['error'], obj=e)
        finally:
            await cxn.close()
            del self.cxns[cxn.cxn_id]
        return ws


    async def start(self, host='127.0.0.1'):
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host, self.port)
        await site.start()
        self.port = self._runner.addresses[0][1]
        self.log(f'Server running on port:{self.port}', tags=['service_start'])
        return self.port


    async def close(self):
        for cxn in list(self.cxns.values()):
            await cxn.close()
        await self._runner.cleanup()


    async def wait(self):
        try:
            await asyncio.Event().wait()
        finally:
            await self.close()



@WSServer.handler('_unk')
async def _unk_handler(cxn, **msg):
    cxn.log(f"Unknown message", obj=msg, tags=['error'])



@WSServer.handler('ping')
async def ping_handler(_, **msg):
    return {k:v for k,v in msg.items() if k not in ['reply','_task_id','blobs']}
