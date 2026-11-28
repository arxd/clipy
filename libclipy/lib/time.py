import asyncio, logging
from datetime import datetime, timezone, timedelta

log = logging.getLogger(__name__)

JST = timezone(timedelta(hours=9))

class Time():
    far_future = datetime(3000,1,1, 0,0,0,0, timezone.utc)
    epoch = datetime(1970,1,1, 0,0,0,0, timezone.utc)
    
    @classmethod
    def from_str(self, s):
        if 'Z' in s: return datetime.strptime(s, '%Y-%m-%dZ%H:%M:%S').replace(tzinfo=timezone.utc)
        return datetime.strptime(s, '%Y-%m-%dJ%H:%M:%S').replace(tzinfo=JST)
        
    @classmethod
    def to_str(self, t):
        return t.astimezone(timezone.utc).strftime('%Y-%m-%dZ%H:%M:%S')

    @classmethod
    def ts_to_jst(self, ts):
        return datetime.fromtimestamp(ts, tz=JST)

    @classmethod
    def at(self, hour=0, minute=0, second=0, month=1, day=1, year=2000, tz=JST):
        return datetime(year,month,day,hour,minute,second,0,JST)

    def now(self, id='unk'):
        return datetime.now(timezone.utc)

    async def sleep(self, seconds, id='unk'):
        await asyncio.sleep(seconds)




class MockTime(Time):
    def __init__(self, now=None):
        self.t = now or Time.epoch
        self._delays = {}
        self._sleeping = []


    def next(self, id, *ts):
        ''' Queue up a sequence of times (or deltas) under a given 'id' tag.
        When now() is called with this 'id' then time will advance as per the sequence
        '''
        self._delays.setdefault(id, [])
        for t in ts:
            assert(isinstance(t, timedelta) or t.tzinfo), f"{id} must have a timezone: {t}"
            self._delays[id].append(t)
        return ts if len(ts) > 1 else ts[0]
        

    def advance(self, t, *, v=1, stacklevel=1):
        if isinstance(t, timedelta): t = self.t + t
        if t <= self.t: raise ValueError(f"Can't go back in time: {self.t}  ->  {t}")
        log(f"time_advance {(t-self.t).total_seconds()/60:.2f}min -> {t}", tags=[f'time'], v=v, stacklevel=stacklevel)
        self.t = t
    # Wake up any sleepers
        for i in range(len(self._sleeping)-1, -1, -1):
            if t >= self._sleeping[i][0]: self._sleeping.pop(i)[1].set()
        

    def now(self, id='unk'):
        delays = self._delays.get(id, [])
        self.advance(delays.pop(0) if delays else timedelta(seconds=1), stacklevel=2)
        log(f"time_now<{id}>: {self.t}", tags=[f'time.{id}'], stacklevel=1)
        return self.t


    async def sleep(self, seconds, id='unk'):
        e = asyncio.Event()
        t = self.t + timedelta(seconds=seconds)
        log(f"time_sleep<{id}> {seconds}s until {t}", tags=[f'time.{id}'], stacklevel=1)
        self._sleeping.append((t, e))
        await e.wait()
        log(f"time_sleep<{id}> awake at {self.t}", tags=[f'time.{id}'], stacklevel=1)
        
    