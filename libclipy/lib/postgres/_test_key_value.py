import asyncio
import pytest, pytest_asyncio, tempfile
from cli import Venv
from . import pg_version, db_hosts
from .cluster import Cluster
from .key_value import KeyValueApi, KeyValue, SeqMismatch
from .connection import Connection
from contextlib import asynccontextmanager
import psycopg

pytestmark = pytest.mark.timeout(5)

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



@pytest_asyncio.fixture()
async def db(cluster):
    async with cluster.connect('test', kv=KeyValueApi()) as db: yield db


# ---------------------------------------------------------------- init

@pytest.mark.asyncio()
async def test_init_seeds_db_version(load_test_data, db):
    assert await db.kv.get(b'db_version', seq=True) == (0, 1)


# ---------------------------------------------------------------- get

@pytest.mark.asyncio()
async def test_get_missing(load_test_data, db):
    assert await db.kv.get(b'x') is None
    assert await db.kv.get(b'x', seq=True) == (None, 0)
    assert await db.kv.get(b'x', seq=True, or_else=42) == (42, 0)


@pytest.mark.asyncio()
async def test_get_existing_ignores_or_else(load_test_data, db):
    await db.kv.set(b'x', 1)
    assert await db.kv.get(b'x', or_else=99) == 1
    assert await db.kv.get(b'x', or_else=99, seq=True) == (1, 1)


# ---------------------------------------------------------------- set / get roundtrip

VALUES = [0, -1, 1.5, 'text', '', 'ünïcödé 日本語', True, False, None, [], [1, 'a', None], {}, {'a': {'b': [1, 2]}}]

@pytest.mark.asyncio()
@pytest.mark.parametrize('value', VALUES)
async def test_roundtrip_values(load_test_data, db, value):
    await db.kv.set(b'k', value)
    assert await db.kv.get(b'k') == value


@pytest.mark.asyncio()
async def test_json_null_is_not_missing(load_test_data, db):
    ''' A stored JSON null must not be confused with a missing key '''
    await db.kv.set(b'k', None)
    assert await db.kv.get(b'k') is None                       # no KeyError
    assert await db.kv.get(b'k', or_else=42) is None           # or_else not used
    assert await db.kv.get(b'k', seq=True) == (None, 1)


@pytest.mark.asyncio()
@pytest.mark.parametrize('key', [b'', b'\x00', b'\x00\x01\xff', b'x' * 1000])
async def test_binary_keys(load_test_data, db, key):
    await db.kv.set(key, 'v')
    assert await db.kv.get(key) == 'v'


@pytest.mark.asyncio()
async def test_similar_keys_are_distinct(load_test_data, db):
    await db.kv.set(b'a', 1)
    await db.kv.set(b'a\x00', 2)
    await db.kv.set(b'', 3)
    assert await db.kv.get(b'a') == 1
    assert await db.kv.get(b'a\x00') == 2
    assert await db.kv.get(b'') == 3


@pytest.mark.asyncio()
async def test_overwrite(load_test_data, db):
    await db.kv.set(b'k', 'one')
    await db.kv.set(b'k', {'two': 2})
    assert await db.kv.get(b'k') == {'two': 2}


# ---------------------------------------------------------------- set return value / seq

@pytest.mark.asyncio()
async def test_set_returns_previous_value(load_test_data, db):
    assert await db.kv.set(b'k', 1) is None      # did not exist
    assert await db.kv.set(b'k', 2) == 1
    assert await db.kv.set(b'k', 3) == 2
    assert await db.kv.get(b'k') == 3


@pytest.mark.asyncio()
async def test_seq_increments_on_every_set(load_test_data, db):
    for i in range(1, 5):
        await db.kv.set(b'k', f'v{i}')
        assert await db.kv.get(b'k', seq=True) == (f'v{i}', i)


@pytest.mark.asyncio()
async def test_seq_is_per_key(load_test_data, db):
    await db.kv.set(b'a', 1)
    await db.kv.set(b'a', 2)
    await db.kv.set(b'b', 1)
    assert (await db.kv.get(b'a', seq=True))[1] == 2
    assert (await db.kv.get(b'b', seq=True))[1] == 1


# ---------------------------------------------------------------- CAS

@pytest.mark.asyncio()
async def test_cas_create_only_if_missing(load_test_data, db):
    await db.kv.set(b'k', 'first', seq=0)
    assert await db.kv.get(b'k', seq=True) == ('first', 1)
    with pytest.raises(SeqMismatch) as e: await db.kv.set(b'k', 'second', seq=0)
    assert (e.value.want_seq, e.value.have_seq) == (0, 1)
    assert await db.kv.get(b'k', seq=True) == ('first', 1)


@pytest.mark.asyncio()
async def test_cas_update_with_current_seq(load_test_data, db):
    await db.kv.set(b'k', 'a')
    v, seq = await db.kv.get(b'k', seq=True)
    await db.kv.set(b'k', 'b', seq=seq)
    assert await db.kv.get(b'k', seq=True) == ('b', 2)


@pytest.mark.asyncio()
async def test_cas_stale_seq_fails_and_leaves_value(load_test_data, db):
    await db.kv.set(b'k', 'a')                  # seq 1
    await db.kv.set(b'k', 'b')                  # seq 2
    with pytest.raises(SeqMismatch) as e: await db.kv.set(b'k', 'stale', seq=1)
    assert (e.value.want_seq, e.value.have_seq) == (1, 2)
    assert await db.kv.get(b'k', seq=True) == ('b', 2)


@pytest.mark.asyncio()
async def test_cas_future_seq_fails(load_test_data, db):
    await db.kv.set(b'k', 'a')
    with pytest.raises(SeqMismatch) as e: await db.kv.set(b'k', 'x', seq=7)
    assert (e.value.want_seq, e.value.have_seq) == (7, 1)


@pytest.mark.asyncio()
async def test_cas_nonzero_seq_on_missing_key_fails(load_test_data, db):
    with pytest.raises(SeqMismatch) as e: await db.kv.set(b'k', 'x', seq=3)
    assert (e.value.want_seq, e.value.have_seq) == (3, 0)
    assert await db.kv.get(b'k') is None     # nothing was created


@pytest.mark.asyncio()
async def test_cas_returns_previous_value(load_test_data, db):
    await db.kv.set(b'k', 'a')
    assert await db.kv.set(b'k', 'b', seq=1) == 'a'
    assert await db.kv.get(b'k', seq=True) == ('b', 2)


@pytest.mark.asyncio()
async def test_failed_cas_does_not_wedge_later_writes(load_test_data, db):
    await db.kv.set(b'k', 1)
    with pytest.raises(SeqMismatch): await db.kv.set(b'k', 2, seq=99)
    await db.kv.set(b'k', 3)
    assert await db.kv.get(b'k', seq=True) == (3, 2)


# ---------------------------------------------------------------- concurrency

@pytest.mark.asyncio()
async def test_concurrent_cas_increments_lose_no_updates(load_test_data, db):
    N = 20

    async def incr():
        while True:
            v, seq = await db.kv.get(b'n', seq=True, or_else=0)
            try:
                await db.kv.set(b'n', v + 1, seq=seq)
                return
            except SeqMismatch:
                continue

    await asyncio.gather(*(incr() for _ in range(N)))
    assert await db.kv.get(b'n', seq=True) == (N, N)


@pytest.mark.asyncio()
async def test_concurrent_unconditional_sets_all_apply(load_test_data, db):
    N = 20
    await asyncio.gather(*(db.kv.set(b'k', i) for i in range(N)))
    value, seq = await db.kv.get(b'k', seq=True)
    assert seq == N                       # every write was applied exactly once
    assert value in range(N)


@pytest.mark.asyncio()
async def test_concurrent_set_previous_values_form_a_chain(load_test_data, db):
    ''' Each set() must return a distinct predecessor, so old values form a chain with no repeats '''
    N = 20
    olds = await asyncio.gather(*(db.kv.set(b'k', i) for i in range(N)))
    assert olds.count(None) == 1                                  # exactly one writer created the key
    non_null = [o for o in olds if o is not None]
    assert len(set(non_null)) == len(non_null)                    # no two writers saw the same predecessor


@pytest.mark.asyncio()
async def test_concurrent_create_only_one_winner(load_test_data, db):
    N = 10
    results = await asyncio.gather(*(db.kv.set(b'k', i, seq=0) for i in range(N)), return_exceptions=True)
    assert sum(r is None for r in results) == 1
    assert all(isinstance(r, SeqMismatch) for r in results if r is not None)
    assert (await db.kv.get(b'k', seq=True))[1] == 1