from pathlib import Path
import sqlite3, os, pickle
from functools import wraps

NULL = type('NULL', tuple(), {'__repr__':lambda _:'NULL'})()
DEFAULT = type('DEFAULT', tuple(), {'__repr__':lambda _:'DEFAULT'})()


def with_db(begin=None):
    ''' A decorator to make sure the method gets the `db` parameter.

    You can set `begin` to start a transaction in the given mode, otherwise no transaction is started.

        DEFERRED  : allow readers and writers
        IMMEDIATE : allow readers for a while, don't allow writers
        EXCLUSIVE : don't allow readers or writers
    '''
    def _decorator(fn):
        @wraps(fn)
        def _fn(self, *args, db=None, **kwargs):
            if db is not None: return fn(self, *args, db=db, **kwargs)
            with self.cxn as db:
                if begin: db.execute(f'BEGIN {begin}')
                try:
                    v = fn(self, *args, db=db, **kwargs)
                    if begin: db.execute('COMMIT')
                    return v
                except BaseException:
                    if begin: db.execute('ROLLBACK')
                    raise

        return _fn
    return _decorator



class DB():
    ''' This is a simple wrapper around an sqlite database that implements some simple versioning.
    '''
    version = 1

    def __init__(self, db_file=':memory:'):
        self.db_file = db_file
        self.root = Path() if db_file == ':memory:' else Path(db_file).parent
        

    def __enter__(self):
        self.cxn = sqlite3.connect(self.db_file, isolation_level=None, check_same_thread=True)
        self.cxn.row_factory = sqlite3.Row
        self.db_init()
        return self


    def __exit__(self, *_):
        self.cxn.close()


    @with_db()
    def db_init(self, *, db):
    # Get the db's current version (zero if the db does not exist
        try:
            v = self.kv(b'_v', db=db)
        except sqlite3.OperationalError:
            v = 0
    # Upgrade
        while v < type(self).version:
            db.execute('BEGIN EXCLUSIVE')
            v = getattr(self, f'upgrade_from_{v}')(db)
            self.kv(b'_v', set=v, db=db)
            db.execute('COMMIT')
    # Make sure the version exactly matches    
        if v > type(self).version:
            raise ValueError(f"The code is too old for the database: {type(self).version} < {v}")


    def upgrade_from_0(self, db):
        self.create_table(db, 'kv',
            'key BLOB PRIMARY KEY',
            'value BLOB',
            tail='WITHOUT ROWID'
        )
        return 1


    def create_table(self, db, name, *rows, tail=''):
        db.execute(f"CREATE TABLE {name} ({','.join(rows)}) {tail}")

 
    @with_db()
    def kv(self, key, *, db, or_else=NULL, set=NULL):
        ''' Get/set values in the key-value table
        '''
        row = db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        if set is DEFAULT: set = or_else if row is None else NULL
        if set is not NULL:
            db.execute("INSERT INTO kv VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, pickle.dumps(set)))
        return or_else if row is None else pickle.loads(row[0])


    @with_db()
    def size(self, *, db):
        if db: db.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        try:
            return os.stat(self.db_file).st_size
        except FileNotFoundError:
            return -1
    