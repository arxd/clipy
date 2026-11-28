import pytest, pytest_asyncio
from cli import Venv
from .cluster import Cluster
from .db import DB
from .key_value import KeyValueApi

pytestmark = pytest.mark.timeout(30)

__venv__ = Venv('libclipy.cli_testing::test', req='psycopg[binary,pool]')


@pytest.fixture(scope="module")
def cluster():
    cluster = Cluster('test', hosts=['x'])
    with cluster.run(tmpfs=True) as c:
        cluster.hosts = [f'127.0.0.1:{c.port}']
        yield cluster



@pytest_asyncio.fixture()
async def load_test_data(cluster):
    with cluster.connect_sync(autocommit=True) as db:
        db.execute(f"DROP DATABASE IF EXISTS test WITH (FORCE)")
        db.execute(f"CREATE DATABASE test")
    async with cluster.connect('test', kv=KeyValueApi()) as db:
        await db.kv.upgrade()
    yield


# ---------------------------------------------------------------- transactions and nesting

class Probe(DB):
    ''' Test-only module for exercising _db_read_write '''

    @DB.rw('SERIALIZABLE')
    async def rw_settings(self, *, db):
        return await self._settings(db)

    @DB.ro('DEFERRED')
    async def deferred_settings(self, *, db):
        return await self._settings(db)

    @staticmethod
    async def _settings(db):
        cur = await db.execute("SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only'), current_setting('transaction_deferrable')")
        return await cur.fetchone()

    @DB.rw()
    async def write_then_fail(self, key, *, db):
        await db.execute("INSERT INTO KeyValue (key, value, seq) VALUES (%s, '1', 1)", (key,))
        raise ValueError("boom")

    @DB.rw('SERIALIZABLE')
    async def catches_nested_failure(self, *, db):
        await self.kv.set(b'before', 1, db=db)
        with pytest.raises(ValueError): await self.write_then_fail(b'inner', db=db)
        await self.kv.set(b'after', 2, db=db)

    @DB.rw('SERIALIZABLE')
    async def sets_then_fails(self, *, db):
        await self.kv.set(b'a', 1, db=db)
        await self.kv.set(b'b', 2, db=db)
        raise ValueError("boom")

    @DB.rw('READ COMMITTED')
    async def too_weak_for_kv(self, *, db):
        await self.kv.set(b'a', 1, db=db)


@pytest_asyncio.fixture()
async def probe(cluster):
    async with cluster.connect('test', probe=Probe(kv=KeyValueApi())) as db: yield db.probe


@pytest.mark.asyncio()
async def test_isolation_level_is_actually_applied(load_test_data, probe):
    ''' Guards against psycopg's implicit BEGIN swallowing our BEGIN ISOLATION LEVEL (pool must be autocommit) '''
    assert await probe.rw_settings() == ('serializable', 'off', 'off')
    assert await probe.deferred_settings() == ('serializable', 'on', 'on')


@pytest.mark.asyncio()
async def test_nested_failure_rolls_back_to_savepoint(load_test_data, probe):
    await probe.catches_nested_failure()
    assert await probe.kv.get(b'before') == 1
    assert await probe.kv.get(b'after') == 2
    assert await probe.kv.get(b'inner') is None    # the nested write was undone


@pytest.mark.asyncio()
async def test_outer_failure_rolls_back_nested_work(load_test_data, probe):
    with pytest.raises(ValueError): await probe.sets_then_fails()
    assert await probe.kv.get(b'a', or_else=None) is None
    assert await probe.kv.get(b'b', or_else=None) is None


@pytest.mark.asyncio()
async def test_nested_call_needing_stronger_isolation_is_rejected(load_test_data, probe):
    with pytest.raises(RuntimeError, match='SERIALIZABLE'): await probe.too_weak_for_kv()
    assert await probe.kv.get(b'a', or_else=None) is None
    