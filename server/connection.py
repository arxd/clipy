from config import local_root
import re, asyncio, json, io, os, random
from . import max_msg_size, BlobError, server_blobs
from aiohttp import web, WSCloseCode

class CxnBase():
    ''' Common to Cxn and WSClient '''
    ext_re = re.compile(r'[A-Za-z0-9]{0,16}')
    def __init__(self):
        self._seq = 0
        self._lock = asyncio.Lock()


    async def send(self, **msg):
        if 'seq' not in msg:
            self._seq += 1
            msg['seq'] = self._seq
        if paths := [b['path'] for b in msg.get('blobs',[])]:
            msg['blobs'] = [{k:v for k,v in b.items() if k != 'path'} for b in msg['blobs']]
        # We can only send one msg with blobs at a time
            async with self._lock:
                await self.ws.send_str(json.dumps(msg))
                for p in paths: await self._send_path(p)
        else:
        # A msg without blobs can be sent soon
            await self.ws.send_str(json.dumps(msg))
        return msg['seq']


    async def _send_path(self, path):
        if isinstance(path, (bytes,bytearray)):
            i = 0
            while len(path)-i > max_msg_size.v:
                await self.ws.send_bytes(path[i:i+max_msg_size.v])
                i += max_msg_size.v
            await self.ws.send_bytes(path[i:])
        else:
            with open(path,'rb') as f:
                while True:
                    data = f.read(max_msg_size.v)
                    await self.ws.send_bytes(data)
                    if len(data) < max_msg_size.v: break


    async def ws_handler(self):
        # FIXME : implement rate_limit
        pending = None
        i, size, f = 0, 0, None
        async for msg in self.ws:
            if msg.type == web.WSMsgType.TEXT:
                msg = json.loads(msg.data)
                if self.no_blobs(msg):
                    self.dispatch(msg)
                elif pending is None:
                    pending = msg
                else:
                    # We have an partial transfer, remove any files that have been created
                    raise NotImplementedError()
            elif msg.type == web.WSMsgType.BINARY:
                if pending is None: raise BlobError('unexpected')
                blob = pending['blobs'][i]
                if f is None: f = p if isinstance(p:=blob['path'], io.BytesIO) else open(p,'wb')
                size += len(msg.data)
                remaining = blob['size'] - size
                if remaining < 0: raise BlobError('overflow')
                f.write(msg.data)
                if remaining == 0:
                    if isinstance(f, io.BytesIO):
                        blob['path'] = f.getvalue()
                    else:
                        f.flush()
                        if blob.get('sync'): os.fsync(f.fileno())
                        f.close()  
                    i, size, f = i+1, 0, None
                    if i == len(pending['blobs']):
                        i = 0
                        self.dispatch(pending)
                        pending = None
            elif msg.type == web.WSMsgType.ERROR:
                raise self.ws.exception()


    def no_blobs(self, msg):
        n_blobs = len(msg.get('blobs',[]))
        if n_blobs == 0: return True
        max_size, max_blobs, exts = self.max_size_blobs_exts(msg)
        if n_blobs > max_blobs: raise BlobError(f'Too many blobs: {n_blobs} > {max_blobs}')
        if (size:=sum(b['size'] for b in msg['blobs'])) > max_size: raise BlobError(f'Blobs too large: {size} > {max_size}')
        for blob in msg['blobs']:
            if blob['size'] < 0 or not isinstance(blob['size'],int): raise BlobError(f'Invalid size')
            if exts is None and 'ext' in blob or exts:
                ext = blob.get('ext','')
                if ext not in exts: raise BlobError(f"Invalid ext: {ext[:16]!r} not in {exts}")
                blob['path'] = self.get_blob_path().with_suffix('.'*bool(ext) + ext)
            else:
                blob['path'] = io.BytesIO()



class Cxn(CxnBase):
    def __init__(self, *, server, ws, cxn_id, account, log):
        super().__init__()
        self.server = server
        self.ws = ws
        self.account = account
        self.log = log
        self.cxn_id = cxn_id
        self.tasks = {}
        self._task_id = 0
        self.log(f"New Cxn {cxn_id}", obj=account.client_info())

    def __repr__(self):
        return f"Cxn#{self.cxn_id}"


    async def close(self):
        self.log(f"closing {len(self.tasks)} tasks  closed?{self.ws.closed}")
        await self.ws.close(code=WSCloseCode.GOING_AWAY)
        self.log(f"closed")
        for task in self.tasks.values(): task.cancel()


    async def ws_handler(self):
        await self.send(cmd='account', account=self.account.client_info())
        await super().ws_handler()


    def max_size_blobs_exts(self, msg):
        handler = self.server.get_handler(msg)
        handler.check_caps(self.account)
        return handler.max_size, handler.max_blobs, handler.exts


    def get_blob_path(self):
        return local_root.v / server_blobs.v / random.randbytes(16).hex()


    def dispatch(self, msg):
        handler = self.server.get_handler(msg)
        self.log(f"msg:{msg.get('cmd','_unk')}", obj=handler.log_obj(msg))
        self._task_id += 1
        msg['_task_id'] = self._task_id
        self.tasks[msg['_task_id']] = asyncio.create_task(handler(self, msg).start())

