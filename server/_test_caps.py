import pytest, pytest_asyncio
import psycopg
from cli import Venv
from libclipy.lib.postgres.cluster import Cluster
from libclipy.lib.postgres.key_value import KeyValueApi
from libclipy.lib.postgres.connection import Connection
from libclipy.lib.postgres.schema import NULL
from libclipy.lib.time import MockTime
from contextlib import asynccontextmanager
from .auth import AuthApi, AuthAccount, Caps
from . import caps_defs

pytestmark = pytest.mark.timeout(5)

__venv__ = Venv('libclipy.cli_testing::test', req='psycopg[binary,pool] aiohttp cryptography')


# A permission has an empty definition.  A role is a space-separated string of other roles and permissions.
DEFS = {
    'a': '', 'b': '', 'c': '', '_d': '', 'view': '', 'edit': '',
    'G1': 'a b',
    'G2': 'b c',
    'G3': 'G1 G2 _d',
    'editor': 'view edit',
}


class FakeDb():
    ''' Records the statements a Table sends instead of running them '''
    def __init__(self, rows=()):
        self.calls, self.rows = [], list(rows)

    async def execute(self, cmd, params=()):
        self.calls.append((cmd, params))
        return self

    async def fetchone(self):
        return self.rows[0] if self.rows else None


@pytest.fixture()
def save_caps(): # FIXME make/use a generic fixture for saving all ConfigVars
    old = caps_defs.v
    yield
    caps_defs.v = old


class Defs(dict):
    ''' A dict that re-assigns caps_defs.v on every change.
    Assigning to a ConfigVar stores a copy, so changing our dict afterwards would otherwise never reach caps_defs.v.
    '''
    def _push(self): caps_defs.v = dict(self)
    def __setitem__(self, k, v): super().__setitem__(k, v); self._push()
    def __delitem__(self, k): super().__delitem__(k); self._push()
    def update(self, *args, **kwargs): super().update(*args, **kwargs); self._push()


@pytest.fixture()
def defs(save_caps):
    ''' Install DEFS as caps_defs.v.  A test can add roles, permissions or `__deprecated__` to the returned dict and caps_defs.v follows. '''
    d = Defs(DEFS)
    d._push()
    return d


@pytest.fixture(scope="module")
def mock_time():
    ''' Deterministic time.  Every now() call advances it by one second, so timestamps are strictly increasing. '''
    return MockTime()


@pytest.fixture(scope="module")
def cluster(mock_time):
    cluster = Cluster('test', hosts=['x'], time=mock_time)
    with cluster.run(tmpfs=True) as c:
        cluster.hosts = [f'127.0.0.1:{c.port}']
        yield cluster


@pytest_asyncio.fixture()
async def load_test_data(cluster):
    with cluster.connect_sync(autocommit=True) as db:
        db.execute(f"DROP DATABASE IF EXISTS test WITH (FORCE)")
        db.execute(f"CREATE DATABASE test")
    async with cluster.connect('test', kv=KeyValueApi(), auth=AuthApi()) as db:
        await db.kv.upgrade()
        await db.auth.upgrade()
    yield


@pytest_asyncio.fixture()
async def db(cluster):
    async with cluster.connect('test', kv=KeyValueApi(), auth=AuthApi()) as db: yield db



def test_Caps(defs):
    defs['__deprecated__'] = 'c a'
    assert(('a','c') in Caps('G1 _d'))



@pytest.mark.asyncio()
async def test_account_get(load_test_data, db):
    act = await db.auth.account_get(name='root')
    assert(act)



# ---------------------------------------------------------------- constructing a Caps

@pytest.mark.parametrize('arg, expected', [
    ('a b',         ['a', 'b']),
    ('  a   b ',    ['a', 'b']),
    ('',            []),
    (['a', 'b'],    ['a', 'b']),
    (('a', 'b'),    ['a', 'b']),
    ([],            []),
    (Caps('a b'),   ['a', 'b']),
])
def test_Caps_cast(arg, expected):
    assert Caps(arg).value == expected


def test_Caps_copies_a_list_argument():
    roles = ['a', 'b']
    c = Caps(roles)
    roles.append('c')
    assert c.value == ['a', 'b']


def test_pg_type():
    assert Caps.pg_type == 'VARCHAR(32)[]'


# ---------------------------------------------------------------- cap_set: resolving roles into permissions

@pytest.mark.parametrize('roles, expected', [
    ('a',           {'a'}),
    ('a b',         {'a', 'b'}),
    ('G1',          {'a', 'b'}),                    # role -> permissions
    ('G2',          {'b', 'c'}),
    ('G3',          {'a', 'b', 'c', '_d'}),         # role -> roles -> permissions
    ('G1 G2',       {'a', 'b', 'c'}),               # overlapping roles share 'b'
    ('G3 G3 a',     {'a', 'b', 'c', '_d'}),         # duplicates
    ('editor',      {'view', 'edit'}),
    ('',            set()),
    ([],            set()),
    (['G1', 'c'],   {'a', 'b', 'c'}),
    (['a b', 'c'],  {'a', 'b', 'c'}),               # an item of the list may itself be space-separated
])
def test_cap_set(defs, roles, expected):
    assert Caps(roles).cap_set == expected          # only permissions, never role names


def test_cap_set_follows_deep_role_chains(defs):
    defs.update(L1='L2', L2='L3', L3='L4', L4='a')
    assert Caps('L1').cap_set == {'a'}


def test_cap_set_of_a_role_defined_in_terms_of_a_role_and_permission(defs):
    defs['R'] = 'G1 view'
    assert Caps('R').cap_set == {'a', 'b', 'view'}


def test_unknown_cap_raises_KeyError(defs):
    with pytest.raises(KeyError): Caps('nope').cap_set


def test_unknown_cap_inside_a_role_raises_KeyError(defs):
    with pytest.raises(ValueError): defs['R'] = 'a nope'


@pytest.mark.parametrize('cycle', [
    {'X': 'X'},
    {'X': 'Y', 'Y': 'X'},
    {'X': 'a Y', 'Y': 'b Z', 'Z': 'X'},
])
def test_role_cycles_are_an_error_not_a_hang(defs, cycle):
    with pytest.raises(ValueError): defs.update(cycle)
    

# ---------------------------------------------------------------- `in`: does it hold *any* of these permissions

@pytest.mark.parametrize('wanted, held, expected', [
    (('a',),                'a',        True),
    (('c',),                'G1',       False),
    (('c', 'a'),            'G1',       True),      # any of them
    (('c', '_d'),           'G1',       False),
    ((),                    'G1',       False),     # asking for nothing
    (('a',),                '',         False),     # holding nothing
    (['a'],                 'G1',       True),      # any iterable
    ({'b'},                 'G1',       True),
    (('view', 'edit'),      'editor',   True),
    (('G1',),               'G1',       False),     # roles are expanded: only permissions can be tested
    (('nobody_has_this',),  'G1',       False),     # an undefined permission is simply not held
# A string is a space-separated list of permissions
    ('a',                   'G1',       True),
    ('view',                'editor',   True),
    ('c a',                 'G1',       True),
    ('c _d',                'G1',       False),
    ('',                    'G1',       False),
    ('  ',                  'G1',       False),
    ('G1',                  'G1',       False),
])
def test_Caps_contains(defs, wanted, held, expected):
    assert (wanted in Caps(held)) is expected


@pytest.mark.parametrize('name', ['a', 'view', 'edit', '_d'])
def test_Caps_contains_a_single_permission_name(defs, name):
    assert name in Caps(name)
    assert name not in Caps('c')


# ---------------------------------------------------------------- to_db: the list of roles that is stored

@pytest.mark.parametrize('roles, expected', [
    ('a',           ['a']),
    ('G1',          ['G1']),                        # roles are stored, not expanded
    ('G3',          ['G3']),
    ('G2 G1 G2',    ['G2', 'G1', 'G2']),            # as given: not sorted or de-duplicated
    (['a', 'G2'],   ['a', 'G2']),
    ('',            []),
    ([],            []),
])
def test_Caps_to_db_is_the_role_list_as_given(defs, roles, expected):
    s = Caps(roles).to_db(None)
    assert isinstance(s, list) and s == expected


# ---------------------------------------------------------------- deprecated caps

@pytest.mark.parametrize('deprecated, roles, expected', [
    ('c a',     'a',        {'a'}),
    ('c a',     'G1',       {'a'}),                 # reached through a role
    ('c a',     'G2',       {'c'}),
    ('c a',     'G1 G2',    {'a', 'c'}),
    ('c a',     'b',        set()),
    ('G2',      'G2',       {'G2'}),                # a deprecated role, named directly
    ('G2',      'G1',       set()),
    ('a G2',    'G1 G2',    {'a', 'G2'}),
    ('',        'G3',       set()),
])
def test_any_depricated(defs, deprecated, roles, expected):
    defs['__deprecated__'] = deprecated
    assert Caps(roles).any_depricated() == expected


def test_any_depricated_without_a_deprecated_entry(defs):
    assert '__deprecated__' not in defs
    assert Caps('G3').any_depricated() == set()


def test_Caps_to_db_refuses_deprecated_caps(defs):
    defs['__deprecated__'] = 'a'
    with pytest.raises(ValueError) as e: Caps('G1').to_db(None)
    assert "'a'" in str(e.value)
    assert Caps('G2').to_db(None) == ['G2']         # unaffected


def test_Caps_to_db_refuses_a_deprecated_role(defs):
    defs['__deprecated__'] = 'G2'
    with pytest.raises(ValueError): Caps('G2').to_db(None)


def test_deprecated_caps_can_still_be_read(defs):
    ''' Existing accounts that hold a deprecated cap must still load and be checked.  Only *writing* it is refused. '''
    defs['__deprecated__'] = 'a'
    c = Caps('G1')
    assert c.cap_set == {'a', 'b'}
    assert ('a',) in c


# ---------------------------------------------------------------- Caps on a record

@pytest.mark.parametrize('value', ['G1 c', ['G1', 'c'], ('G1', 'c'), Caps('G1 c')])
def test_account_set_caps(value):
    acct = AuthAccount()
    acct.caps = value
    assert type(acct.caps) is Caps and acct.caps.value == ['G1', 'c']


def test_account_constructor_sets_caps():
    acct = AuthAccount(name='alice', caps='G1')
    assert type(acct.caps) is Caps and acct.caps.value == ['G1']


def test_account_caps_can_be_replaced():
    acct = AuthAccount(caps='G1')
    acct.caps = 'G2'
    assert acct.caps.value == ['G2']


@pytest.mark.parametrize('v', [None, NULL])
def test_account_set_caps_to_None_or_NULL(v):
    acct = AuthAccount(caps='G1')
    acct.caps = v
    assert acct.caps is v


@pytest.mark.parametrize('v', ['', []])
def test_account_empty_caps_are_set_not_missing(v):
    acct = AuthAccount(caps=v)
    assert acct.caps.value == []
    assert acct.bound() == ['caps']                 # unlike None, empty caps are written


def test_account_unset_caps_raises_AttributeError():
    with pytest.raises(AttributeError): AuthAccount().caps


def test_account_class_level_access_is_the_field():
    assert AuthAccount.caps is AuthAccount.fields['caps']


def test_account_loaded_from_a_row():
    acct = AuthAccount(['G1', 'c'], fields=('caps',))           # what select_one does: a VARCHAR[] comes back as a list
    assert type(acct.caps) is Caps and acct.caps.value == ['G1', 'c']


def test_account_loaded_from_a_full_row():
    now = MockTime().now()
    acct = AuthAccount(1, 'alice', b'salt', b'hash', ['G1'], now, now)
    assert type(acct.caps) is Caps and acct.caps.value == ['G1']
    assert acct.name == 'alice' and acct.id == 1


def test_account_loaded_from_a_row_with_empty_caps():
    acct = AuthAccount([], fields=('caps',))
    assert type(acct.caps) is Caps and acct.caps.value == []


def test_account_loaded_from_a_row_with_NULL_caps():
    assert AuthAccount(None, fields=('caps',)).caps is NULL


@pytest.mark.parametrize('roles', ['a', 'G1', 'G3', 'G1 G2 editor', ['c', 'G2'], ''])
def test_account_caps_survive_a_write_read_cycle(defs, roles):
    written = AuthAccount(caps=roles).to_db('caps')
    read = AuthAccount(*written, fields=('caps',))
    assert read.to_db('caps') == written
    assert read.caps.value == AuthAccount(caps=roles).caps.value


def test_account_bound_fields():
    assert AuthAccount(caps='G1').bound() == ['caps']
    assert AuthAccount(name='alice').bound() == ['name']
    assert AuthAccount(name='alice', caps=None).bound() == ['name']          # None means "leave it alone"


def test_account_to_db_of_unset_and_NULL_caps():
    assert AuthAccount().to_db('caps') == (None,)
    acct = AuthAccount()
    acct.caps = NULL
    assert acct.to_db('caps') == (None,)


def test_account_to_db_validates_caps(defs):
    with pytest.raises(KeyError): AuthAccount(caps='nope').to_db('caps')
    defs['__deprecated__'] = 'a'
    with pytest.raises(ValueError): AuthAccount(caps='G1').to_db('caps')


def test_account_table_has_one_caps_column():
    sql = str(AuthAccount)
    assert 'caps VARCHAR(32)[] NOT NULL,' in sql
    assert 'caps_roles' not in sql


@pytest.mark.asyncio()
async def test_account_insert_writes_caps(defs):
    db = FakeDb()
    await AuthAccount(name='alice', caps='G1 c').insert(db)
    assert db.calls == [('INSERT INTO AuthAccount (name,caps) VALUES (%s,%s)', ('alice', ['G1', 'c']))]


@pytest.mark.asyncio()
async def test_account_insert_writes_empty_caps(defs):
    db = FakeDb()
    await AuthAccount(name='alice', caps='').insert(db)
    assert db.calls == [('INSERT INTO AuthAccount (name,caps) VALUES (%s,%s)', ('alice', []))]


@pytest.mark.asyncio()
async def test_account_insert_refuses_deprecated_caps_before_touching_the_db(defs):
    defs['__deprecated__'] = 'a'
    db = FakeDb()
    with pytest.raises(ValueError): await AuthAccount(name='alice', caps='a').insert(db)
    assert db.calls == []


@pytest.mark.asyncio()
async def test_account_update_writes_caps(defs):
    db = FakeDb()
    await AuthAccount(caps='G2').update(db, where='name=%s', values=('alice',))
    assert db.calls == [('UPDATE AuthAccount SET caps=%s WHERE name=%s', (['G2'], 'alice'))]


@pytest.mark.asyncio()
async def test_account_update_without_caps_leaves_caps_alone(defs):
    db = FakeDb()
    await AuthAccount(caps=None, pw_hash=b'x').update(db, where='name=%s', values=('alice',))
    assert db.calls == [('UPDATE AuthAccount SET pw_hash=%s WHERE name=%s', (b'x', 'alice'))]


@pytest.mark.asyncio()
async def test_account_select_builds_caps(defs):
    db = FakeDb(rows=[(1, 'alice', b'salt', b'hash', ['G1'], None, None)])
    acct = await AuthAccount.get(db, name='alice')
    assert acct.caps.value == ['G1'] and acct.caps.cap_set == {'a', 'b'}


# ---------------------------------------------------------------- repr

def test_Caps_repr():
    assert repr(Caps('G1 c')) == "Caps(['G1', 'c'])"
    assert repr(Caps('')) == "Caps([])"
    assert repr(AuthAccount.fields['caps']) == 'Caps<VARCHAR(32)[]>'     # the field itself, not a value


def test_account_repr_shows_caps():
    assert repr(AuthAccount(caps='G1 c')) == "acnt_NEW['G1', 'c']"
    assert f"{AuthAccount(caps='G1 c'):c}" == "acnt_NEW['G1', 'c']"


def test_account_format_without_the_c_flag_omits_caps():
    assert f"{AuthAccount(caps='G1')}" == 'acnt_NEW'


def test_account_repr_without_caps():
    assert repr(AuthAccount(name='alice')) == 'acnt_NEW[??]'


def test_account_repr_uses_the_secret_id():
    acct = AuthAccount(id=5, caps='G1')
    assert repr(acct) == f"acnt_{acct.id_to_b32()}['G1']"


@pytest.mark.parametrize('v', [None, NULL])
def test_account_repr_with_None_or_NULL_caps_does_not_raise(v):
    ''' repr() is used in logs and in assertion messages, so it must never raise '''
    acct = AuthAccount()
    acct.caps = v
    assert repr(acct).startswith('acnt_NEW')


# ---------------------------------------------------------------- Caps in the database

async def _insert_account(db, name, caps):
    now = db.time.now()                                                   # db is a Connection: it shares the cluster's MockTime
    acct = AuthAccount(name=name, salt=b'0' * 16, pw_hash=b'0' * 32, caps=caps, iat=now, mat=now)
    async with db.pools[0].connection() as c: await acct.insert(c)       # skips the (slow) password hashing of AuthApi.account_set


@pytest.mark.asyncio()
async def test_caps_are_stored_as_an_array_of_roles(load_test_data, db, defs):
    await _insert_account(db, 'alice', 'G3 editor')
    async with db.pools[0].connection() as c:
        cur = await c.execute("SELECT caps FROM AuthAccount WHERE name='alice'")
        assert await cur.fetchone() == (['G3', 'editor'],)


@pytest.mark.asyncio()
async def test_empty_caps_are_stored_as_an_empty_array(load_test_data, db, defs):
    await _insert_account(db, 'alice', '')
    async with db.pools[0].connection() as c:
        cur = await c.execute("SELECT caps, cardinality(caps) FROM AuthAccount WHERE name='alice'")
        assert await cur.fetchone() == ([], 0)
    acct = await db.auth.account_get(name='alice')
    assert type(acct.caps) is Caps and acct.caps.value == []
    assert acct.caps.cap_set == set()


@pytest.mark.asyncio()
async def test_caps_are_loaded_from_the_db(load_test_data, db, defs):
    await _insert_account(db, 'alice', 'G3')
    acct = await db.auth.account_get(name='alice')
    assert type(acct.caps) is Caps and acct.caps.value == ['G3']
    assert acct.caps.cap_set == {'a', 'b', 'c', '_d'}
    assert ('c',) in acct.caps and ('view',) not in acct.caps


@pytest.mark.asyncio()
async def test_updating_caps(load_test_data, db, defs):
    await _insert_account(db, 'alice', 'G1')
    async with db.pools[0].connection() as c:
        await AuthAccount(caps='G2 editor').update(c, where='name=%s', values=('alice',))
    acct = await db.auth.account_get(name='alice')
    assert acct.caps.value == ['G2', 'editor']


@pytest.mark.asyncio()
async def test_accounts_can_be_found_by_role_in_sql(load_test_data, db, defs):
    await _insert_account(db, 'alice', 'G1 editor')
    await _insert_account(db, 'bob', 'G2')
    async with db.pools[0].connection() as c:
        cur = await c.execute("SELECT name FROM AuthAccount WHERE 'G1' = ANY(caps) ORDER BY name")
        assert await cur.fetchall() == [('alice',)]


@pytest.mark.asyncio()
async def test_role_names_are_limited_to_32_characters_by_the_column(defs):
    ok, too_long = 'r' * 32, 'r' * 33
    with pytest.raises(ValueError): defs.update({ok: '', too_long: ''})
    