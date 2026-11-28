from .db import DB
from .schema import Table, Jsonb, Bigint, Bytes, NULL

class SeqMismatch(Exception):
    def __init__(self, want_seq, have_seq, value):
        super().__init__(f"Sequence mismatch: Expecting {want_seq} but DB has {value!r}@{have_seq}")
        self.want_seq = want_seq
        self.have_seq = have_seq
        self.value = value


class KeyValue(Table):
    key = Bytes(key='primary')
    value = Jsonb(nullable=True)
    seq = Bigint()


class KeyValueApi(DB):
    ''' A key-value table with binary keys and json values using a `seq` for CAS.

    seq semantics:
        A key that does not exist has seq 0.
        Creating a key gives it seq 1 and every later set increments it.
        So `set(k, v, seq=0)` means "create only if the key does not exist".
    '''

    @DB.rw()
    async def upgrade(self, *, db):
        await KeyValue.create_table(db)
        await self.set(b'db_version', value=0, db=db)


    @DB.ro(None)
    async def get(self, key, *, db, or_else=None, seq=False):
        ''' Return the json value for key or return `or_else` if it is supplied.
        If `seq` is True then a tuple (value, seq) is returned for later CAS setting.
        This will return None if the key has not been set, or if it has been nulled.
        '''
        row = await KeyValue.select_one(db, 'value', 'seq', where='key=%s', values=(key,))
        if row is None: return (or_else, 0) if seq else or_else
        return row if seq else row[0]


    @DB.rw()
    async def set(self, key, value, *, db, seq=None):
        ''' Set a key=value and return the previous value

        If `seq` is given then assert it before setting or raise SeqMismatch(want_seq, have_seq, cur_value).

        If you need strong idempotency then you should pass `seq`, otherwise it is a toss-up as to which competing transaction comes first.
        '''
        old, have = await self.get(key, db=db, seq=True)
        if seq is not None and seq != have: raise SeqMismatch(seq, have, old)
        await db.execute(
            f"INSERT INTO KeyValue ({','.join(KeyValue.fields)}) VALUES (%s, %s, %s) "
            "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, seq=EXCLUDED.seq",
            KeyValue(key=key, value=NULL if value is None else value, seq=have+1).to_db())
        return old



    def id_to_b32(self):
        x = (self.id ^ self.id_mask).to_bytes(8, 'big', signed=True)
        return base64.b32encode(x).translate(SecretID.encode)[:13].decode('ascii')

    def id_from_b32(self, b32_id):
        x = base64.b32decode(b32_id.encode('ascii').translate(SecretID.decode)+b'===')
        return int.from_bytes(x, 'big', signed=True) ^ self.id_mask
