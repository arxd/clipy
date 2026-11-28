import asyncio, logging, random
from functools import wraps, partial
from types import SimpleNamespace
import psycopg


MAX_RETRIES = 10        # default number of retries (so up to MAX_RETRIES+1 attempts)
BACKOFF_BASE = 0.05     # seconds; doubles every attempt, with jitter
BACKOFF_CAP = 2.0


class DB():
    ''' This represents our application's interface to the database.
    Subclass DB to provide a 'module' api for a set of related functionality.
    '''

    def __init__(self, **kwargs):
        for k,v in kwargs.items(): setattr(self, k, v)
        # self.cxn will be set when the module is bound to a Connection

    @classmethod
    def create_table(self, db, name, *rows, tail=''):
        db.execute(f"CREATE TABLE {name} ({','.join(rows)}) {tail}")


    @classmethod
    def rw(self, isolation_level='SERIALIZABLE', *, retry=True):
        ''' A decorator that provides a method with a writable connection.
        See _db_read_write for the meaning of the arguments.
        '''
        return partial(_db_read_write, False, isolation_level, retry)


    @classmethod
    def ro(self, isolation_level='READ COMMITTED', *, retry=True):
        ''' A decorator that provides a method with a read-only connection.
        See _db_read_write for the meaning of the arguments.
        '''
        return partial(_db_read_write, True, isolation_level, retry)



# isolation_level -> (level used in BEGIN, strength).  A nested call may only run inside a transaction at least this strong.
_LEVELS = {
    None:             (None, 0),
    'READ COMMITTED': ('READ COMMITTED', 1),
    'SERIALIZABLE':   ('SERIALIZABLE', 2),
    'DEFERRED':       ('SERIALIZABLE', 3),
}

# The transactions currently open, keyed by id(db), so that nested calls can check what they are running inside.
_active = {}

# SQLSTATEs for which the server rejected or rolled back the transaction, so nothing was applied.
_NOT_APPLIED = {
    '40001',    # serialization_failure
    '40P01',    # deadlock_detected
    '57P03',    # cannot_connect_now (server still starting up or in recovery)
}
# SQLSTATEs (beyond class 08) meaning the connection was lost.
_CONN_LOST = {
    '57P01',    # admin_shutdown
    '57P02',    # crash_shutdown
}
_NETWORK_ERRORS = (psycopg.OperationalError, ConnectionError, TimeoutError)  # includes psycopg_pool's PoolTimeout and PoolClosed


def _retryable(e, read_only):
    ''' Is it potentially useful to run the whole transaction again after `e`?
    '''
    if isinstance(e, psycopg.Error): state = e.sqlstate     # None for errors that did not come from the server
    elif isinstance(e, OSError): state = None
    else: return False
# The server told us nothing was applied
    if state in _NOT_APPLIED: return True
# We wrote to a server that is (now) read-only: a failover.  By the next attempt the cluster topology may have caught up.
    if state == '25006': return not read_only
# Otherwise only a lost connection is worth retrying.
# If it was lost during COMMIT then the first attempt may have been applied.  Writers must tolerate that (see _db_read_write).
    if state is None: return isinstance(e, _NETWORK_ERRORS)
    return state.startswith('08') or state in _CONN_LOST


def _backoff(attempt):
    d = min(BACKOFF_CAP, BACKOFF_BASE * 2 ** (attempt - 1))
    return d / 2 + random.random() * d / 2


async def _quiet(coro):
    ''' Await cleanup work whose failure must not hide the error that made us clean up.
    '''
    try: await coro
    except (psycopg.Error, OSError): pass


def _db_read_write(read_only, isolation_level, retry, fn):
    '''
    retry:
        True : Retry up to MAX_RETRIES times.  An int gives the number of retries.  False or 0 disables retries.
        The whole transaction (BEGIN to COMMIT) is run again, so the method must have no side effects outside the db.
        A transaction is retried when the server rolled it back because of a serialization failure or deadlock,
        when a write hit a server that is now read-only (failover), and on connection errors (including pool timeouts).
        Exceptions raised by the method itself, like SeqMismatch or KeyError, are never retried.

    Writers must be idempotent.  If the connection is lost during COMMIT we can't know whether it was applied, and we retry anyway.
    So a method may run again after its first attempt succeeded (e.g. a CAS that now raises SeqMismatch).
    This is no different from the application failing after a successful commit, so callers have to cope with it regardless.

    isolation_level:
        None : We don't need a transaction.
        READ COMMITTED : Your db snapshot is right before a statement is executed.  Never throws serialization errors.
        SERIALIZABLE : The whole txn sees a single snapshot from right before the first statement.  May throw
        DEFERRED : (ro only) Same as SERIALIZABLE but never throws serialization errors at the expense of possibly getting delayed.

    Nested calls:
        A method can call another one by passing its own `db`.  The nested call joins the open transaction.
        It runs in a SAVEPOINT, so if it raises, only its own changes are undone and the caller may catch the error and continue.
        It is not retried on its own: a serialization failure propagates out and the outermost method is retried.
        The enclosing transaction must be at least as strong as the nested method needs (and writable if the nested method writes),
        otherwise RuntimeError is raised, since the nested method would silently lose the guarantees it asked for.
        Methods with isolation_level=None need no transaction and are called directly.

    The pool's connections must be created with autocommit=True because we issue BEGIN/COMMIT ourselves.
    Otherwise psycopg starts its own transaction first, and BEGIN ISOLATION LEVEL ... is ignored (with a warning).
    '''
    # REPEATABLE READ : I don't understand this well enough to use it correctly.  You could see a db state that wouldn't have occurred if all transactions had run strictly serially (serialization anomoly: https://www.postgresql.org/docs/current/transaction-iso.html)
    if isolation_level not in _LEVELS: raise ValueError(f"Unknown isolation_level: {isolation_level!r}")
    if isolation_level == 'DEFERRED' and not read_only: raise ValueError("DEFERRED is only available for DB.ro")
    sql_level, strength = _LEVELS[isolation_level]
    begin = sql_level and (f"BEGIN ISOLATION LEVEL {sql_level} READ {'ONLY' if read_only else 'WRITE'}"
                           f"{' DEFERRABLE' if isolation_level == 'DEFERRED' else ''}")
    max_retries = MAX_RETRIES if retry is True else int(retry)


    async def _nested(self, db, args, kwargs):
        if isolation_level is None: return await fn(self, *args, db=db, **kwargs)
        txn = _active.get(id(db))
        if txn is None:
            raise RuntimeError(f"{fn.__qualname__} needs a {isolation_level} transaction, but the db it was given is not in one")
        if strength > txn.strength or (not read_only and txn.read_only):
            raise RuntimeError(f"{fn.__qualname__} needs {isolation_level} READ {'ONLY' if read_only else 'WRITE'}, "
                               f"but the enclosing transaction is {txn.level} READ {'ONLY' if txn.read_only else 'WRITE'}")
        txn.depth += 1
        sp = f'sp_{txn.depth}'
        try:
            await db.execute(f'SAVEPOINT {sp}')
            try:
                v = await fn(self, *args, db=db, **kwargs)
            except BaseException:
                await _quiet(db.execute(f'ROLLBACK TO SAVEPOINT {sp}'))
                await _quiet(db.execute(f'RELEASE SAVEPOINT {sp}'))
                raise
            await db.execute(f'RELEASE SAVEPOINT {sp}')
            return v
        finally:
            txn.depth -= 1


    @wraps(fn)
    async def _fn(self, *args, db=None, **kwargs):
        if db is not None: return await _nested(self, db, args, kwargs)
        attempt = 0
        while True:
            attempt += 1
            try:
            # Choose the pool inside the loop: the topology may change between attempts
                pool = self.cxn.pools[random.randrange(len(self.cxn.pools)) if read_only else 0]
                async with pool.connection() as db:
                    if begin:
                        await db.execute(begin)
                        _active[id(db)] = SimpleNamespace(level=isolation_level, strength=strength, read_only=read_only, depth=0)
                    try:
                        v = await fn(self, *args, db=db, **kwargs)
                        if begin: await db.execute('COMMIT')
                        return v
                    except BaseException:
                        if begin: await _quiet(db.execute('ROLLBACK'))
                        raise
                    finally:
                        _active.pop(id(db), None)
            except Exception as e:
                if attempt > max_retries or not _retryable(e, read_only): raise
                delay = _backoff(attempt)
                self.cxn.log(f"{fn.__qualname__}: attempt {attempt} failed ({type(e).__name__}: {e}); retrying in {delay:.2f}s", tags=['warn'])
                await asyncio.sleep(delay)
    return _fn
