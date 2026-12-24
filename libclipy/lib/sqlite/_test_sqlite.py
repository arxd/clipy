import pytest
from .sqlite import Sqlite, NULL, DEFAULT

def test_kv():
    ''' Test the functionality of the key-value store
    '''
    with Sqlite() as db:
        assert(db.kv(b'_v') == type(db).version)
        assert(db.kv(b'bob') == NULL)
        assert(db.kv(b'bob', or_else=True) == True)
        assert(db.kv(b'bob') == NULL)
        assert(db.kv(b'bob', set=DEFAULT) == NULL)
        assert(db.kv(b'bob') == NULL)
        assert(db.kv(b'bob', or_else=42, set=DEFAULT) == 42)
        assert(db.kv(b'bob') == 42)
        assert(db.kv(b'bob', or_else=50, set=DEFAULT) == 42)
        assert(db.kv(b'bob') == 42)
        assert(db.kv(b'bob', or_else=50, set=60) == 42)
        assert(db.kv(b'bob', set=70) == 60)
        assert(db.kv(b'bob') == 70)



def test_upgrade(tmp_path):
    ''' Upgrades are only called once
    '''
    class _Sqlite(Sqlite):
        version=2
        def upgrade_from_1(self, db):
            self.kv(b'x', set=self.kv(b'x',or_else=0,db=db) + 1, db=db)
            return 2
    with _Sqlite(db_file=tmp_path/'db.sqlite') as db:
        assert(db.kv(b'x') == 1)
    with _Sqlite(db_file=tmp_path/'db.sqlite') as db:
        assert(db.kv(b'x') == 1)



def test_db_newer_than_code(tmp_path):
    ''' A ValueError is raised if the database version exceeds the code version
    '''
    class _Sqlite(Sqlite):
        version=2
        def upgrade_from_1(self, db):
            return 3
    with pytest.raises(ValueError): _Sqlite().__enter__()
