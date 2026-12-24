import copy
import pytest
from datetime import datetime, timezone
from libclipy.core.config import local_root
from libclipy.core.errors import CmdError
from libclipy.tools.gpg import Gpg
from libclipy.lib.time import MockTime
from .vault import Vault, Secret

NAMES = ('root', 'dev', 'ops', 'both', 'outsider')
_home = lambda name: local_root.path(f'test/gnupg/{name}')

SECRETS = {
    'dev_secret': {'token': 'dev-123', 'mixed': [1, 2.5, None, True, {'deep': 'x'}]},
    'ops_secret': {'password': 'ünï©ödé 日本語 "quoted"'},
    'shared': 'shared-value',
    'root_secret': {'nested': {'a': [1, {'b': 2}]}},
}
ROLES = {'dev_secret': ['dev'], 'ops_secret': ['ops'], 'shared': ['dev', 'ops'], 'root_secret': []}

# Which secrets each user can see in the `fresh_vault` below.  Root also sees the 'keys' and 'roles' secrets, and the
# 'created' and 'modified' timestamps (nothing grants other roles access to them).
VISIBLE = {
    'root': set(SECRETS) | {'keys', 'roles', 'created', 'modified'},
    'dev':  {'dev_secret', 'shared'},
    'ops':  {'ops_secret', 'shared'},
    'both': {'dev_secret', 'ops_secret', 'shared'},
}


def _ensure_key(name):
    conf = local_root.path(f'test/gnupg/{name}/gpg.conf', ensure=True)
    if not conf.exists(): conf.write_text('trust-model always\n') # Imported keys are not signed; stop gpg asking whether to use them
    gpg = Gpg(home=_home(name))
    keys = gpg.keys(private=True)
    if not keys:
        gpg('--batch', '--pinentry-mode', 'loopback', '--passphrase', '',
            '--quick-gen-key', f'{name} <{name}@vault.test>', 'pqc', 'default', 'never').call()
        keys = gpg.keys(private=True)
    return next(iter(keys))


def _as(name, **kwargs):
    ''' A Vault that decrypts as the named test user. '''
    return Vault.fresh(home=_home(name), **kwargs)


def _read_as(name):
    ''' Everything the named test user can decrypt from the vault file. '''
    vault = _as(name)
    vault.load()
    return vault.secrets


@pytest.fixture(scope="module")
def keys():
    keys = {name:_ensure_key(name) for name in NAMES}
# import public keys to root's keychain
    pub = local_root.path('test/gnupg')
    for name in keys:
        asc = pub/f'{name}.asc'
        if not asc.exists(): Gpg(home=_home(name)).export_key(keys[name], str(asc))
    gpg = Gpg(home=_home('root'))
    have = gpg.keys()
    for name in [n for n,k in keys.items() if k not in have]: gpg('--import', str(pub/f'{name}.asc')).call()
# Go
    yield keys
    for name in keys: Gpg(home=_home(name)).kill_agent().call()


@pytest.fixture(autouse=True)
def tmp_vault(tmp_path):
    Vault.path.v = tmp_path/'secrets.vault'



@pytest.fixture()
def clock():
    ''' Time starts at the epoch and each now() moves it forward one second. '''
    return MockTime()



@pytest.fixture()
def fresh_vault(keys, clock):
    ''' root + dev + ops + both, saved by root, with the secrets visible according to ROLES. '''
    vault = Vault.fresh(home=_home('root'), time=clock)
    vault.secrets = {
        **copy.deepcopy(SECRETS),
        'keys': {keys['root']: ['root'], keys['dev']:['dev'], keys['ops']:['ops'], keys['both']:['dev','ops']},
        'roles': dict(ROLES),
    }
    vault.save()                                        # Stamps created and modified
    yield vault



# ---------------------------------------------------------------------------------------------------------------------
# Gpg: the environment the Vault tests rely on.  If these fail the problem is gpg/test setup, not Vault.
# ---------------------------------------------------------------------------------------------------------------------

def test_normalize_fingerprint(keys):
    assert(Gpg.normalize_fingerprint('ab12 cd34  ef56') == 'AB12CD34EF56')
    assert(Gpg.normalize_fingerprint(keys['root']) == keys['root'])
    assert(Gpg.normalize_fingerprint(None) == None)



@pytest.mark.parametrize('name', NAMES)
def test_each_user_has_only_their_own_key(keys, name):
    assert(set(Gpg(home=_home(name)).keys(private=True)) == {keys[name]})



def test_encrypt_decrypt_roundtrip(keys):
    blob = Gpg(home=_home('root')).encrypt(b'hello vault', keys['dev'], keys['ops'])
    for name in ('dev', 'ops'):
        assert(bytes(Gpg(home=_home(name)).decrypt(blob)) == b'hello vault')
    with pytest.raises(CmdError):
        Gpg(home=_home('both')).decrypt(blob)



def test_decrypt_accepts_a_memoryview(keys):
    ''' Vault.load slices sub chunks out of a bigger buffer, so decrypt is handed memoryview slices. '''
    blob = bytes(Gpg(home=_home('root')).encrypt(b'hello vault', keys['dev']))
    view = memoryview(b'xx' + blob + b'yy')[2:-2]
    assert(bytes(view) == blob)                         # Sanity check: the slice is exactly the ciphertext
    assert(bytes(Gpg(home=_home('dev')).decrypt(view)) == b'hello vault')



# ---------------------------------------------------------------------------------------------------------------------
# Vault: saving and loading
# ---------------------------------------------------------------------------------------------------------------------

def test_minimal_vault_roundtrip(keys, clock):
    vault = _as('root', time=clock)
    vault.secrets = {'keys': {keys['root']: ['root']}, 'roles': {}}
    vault.save()
    assert(vault.vault_path().is_file())
    stamp = clock.t.isoformat()
    assert(_read_as('root') == {'keys': {keys['root']: ['root']}, 'roles': {}, 'created': stamp, 'modified': stamp})



def test_json_values_survive(fresh_vault):
    secrets = _read_as('root')
    assert({name: secrets[name] for name in SECRETS} == SECRETS)



def test_getitem_and_getattr(fresh_vault):
    vault = _as('dev')
    assert(vault['shared'] == 'shared-value')                   # Loaded lazily on first access
    assert(vault.dev_secret == SECRETS['dev_secret'])



def test_missing_vault_file(keys):
    with pytest.raises(FileNotFoundError):
        _as('root').load()



@pytest.mark.parametrize('plain', [b'\x00\x01', b'\x00\x00\x00\x10{"a": 1}'], ids=['short header', 'short body'])
def test_truncated_chunks_are_rejected(keys, plain):
    vault = _as('root')
    vault.vault_path().write_bytes(bytes(vault.gpg.encrypt(plain, keys['root'])))
    with pytest.raises(ValueError):
        vault.load()



def test_plan_makes_one_chunk_per_audience_and_nests_them(fresh_vault, keys):
    ''' Uses the shape documented on Vault._plan: (top, {audience: {name: value, None: [child audiences]}}) '''
    top, chunks = fresh_vault._plan()
    everyone = frozenset(keys[n] for n in ('root', 'dev', 'ops', 'both'))
    audience_of = {name: frozenset(keys[u] for u, seen in VISIBLE.items() if name in seen) for name in VISIBLE['root']}
    assert(top == everyone)
    assert(set(chunks) == set(audience_of.values()) | {top})            # One chunk per distinct audience
# Every secret is in exactly one chunk, the one for its audience
    placed = {}
    for audience, chunk in chunks.items():
        for name in chunk:
            if name is None: continue
            assert(name not in placed)
            placed[name] = audience
    assert(placed == audience_of)
# Every chunk but top is nested exactly once, inside a chunk that everyone who can read it can also read
    parents = {}
    for audience, chunk in chunks.items():
        for child in chunk[None]:
            assert(child not in parents)
            assert(child < audience)
            parents[child] = audience
    assert(set(parents) == set(chunks) - {top})



# ---------------------------------------------------------------------------------------------------------------------
# Vault: timestamps
# ---------------------------------------------------------------------------------------------------------------------

def test_save_stamps_modified_with_the_vaults_clock(fresh_vault, clock):
    before = _read_as('root')
    assert(before['modified'] == before['created'])             # The first save sets both
    fresh_vault.modify(shared='changed')
    after = _read_as('root')
    assert(after['modified'] == clock.t.isoformat())
    assert(datetime.fromisoformat(after['modified']) > datetime.fromisoformat(before['modified']))
    assert(after['created'] == before['created'])               # Only `modified` changes



def test_save_keeps_an_existing_created_time(keys, clock):
    vault = _as('root', time=clock)
    vault.secrets = {'keys': {keys['root']: ['root']}, 'roles': {}, 'created': 'long ago'}
    vault.save()
    secrets = _read_as('root')
    assert(secrets['created'] == 'long ago')
    assert(secrets['modified'] == clock.t.isoformat())



def test_default_clock_is_real_time(keys):
    vault = _as('root')
    vault.secrets = {'keys': {keys['root']: ['root']}, 'roles': {}}
    before = datetime.now(timezone.utc)
    vault.save()
    after = datetime.now(timezone.utc)
    secrets = _read_as('root')
    assert(before <= datetime.fromisoformat(secrets['modified']) <= after)
    assert(secrets['created'] == secrets['modified'])



# ---------------------------------------------------------------------------------------------------------------------
# Vault: who can see what
# ---------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('name', VISIBLE)
def test_each_user_sees_exactly_their_roles_secrets(fresh_vault, name):
    assert(set(_read_as(name)) == VISIBLE[name])



def test_secrets_with_no_role_entry_are_root_only(fresh_vault):
    fresh_vault.modify(brand_new='x')
    assert(_read_as('root')['brand_new'] == 'x')
    for name in ('dev', 'ops', 'both'):
        assert('brand_new' not in _read_as(name))



def test_hidden_secret_is_a_keyerror(fresh_vault):
    vault = _as('dev')
    with pytest.raises(KeyError): vault['ops_secret']
    with pytest.raises(KeyError): vault['keys']



def test_outsider_cannot_decrypt_the_vault(fresh_vault):
    with pytest.raises(PermissionError):
        _as('outsider').load()



def test_user_with_no_roles_can_open_the_vault_but_sees_nothing(fresh_vault, keys):
    ''' Adding them grows the outermost audience, which pushes `shared` into a sub chunk they can not open.
    modify_key deletes a key that has no roles, so put the key in directly.
    '''
    fresh_vault.keys[keys['outsider']] = []
    fresh_vault.save()
    assert(_read_as('outsider') == {})
    assert({name: set(_read_as(name)) for name in VISIBLE} == VISIBLE)



def test_secret_computed_value(fresh_vault, keys, monkeypatch):
    monkeypatch.setattr(Vault, '_instance', _as('root'), raising=False)      # Vault() is a singleton
    assert(Secret('shared').computed_value() == 'shared-value')



def test_secret_default(fresh_vault, monkeypatch):
    ''' The default is used only when the secret can not be read. '''
    monkeypatch.setattr(Vault, '_instance', _as('dev'), raising=False)
    assert(Secret('shared', default='fallback').computed_value() == 'shared-value')     # Visible: default ignored
    for name in ('ops_secret', 'no_such_secret'):                                       # Hidden and missing
        assert(Secret(name, default='fallback').computed_value() == 'fallback')
        assert(Secret(name, default='').computed_value() == '')                         # Falsy is still a default
        with pytest.raises(KeyError):
            Secret(name).computed_value()


# ---------------------------------------------------------------------------------------------------------------------
# Vault: changing it
# ---------------------------------------------------------------------------------------------------------------------

def test_modify_roles_grants_and_revokes_access(fresh_vault):
    fresh_vault.modify({'dev_secret': ['dev', 'ops']})
    assert(_read_as('ops')['dev_secret'] == SECRETS['dev_secret'])
    fresh_vault.modify({'dev_secret': ['dev']})
    assert('dev_secret' not in _read_as('ops'))
    assert('dev_secret' in _read_as('both'))



def test_modify_replaces_a_secret(fresh_vault):
    fresh_vault.modify(shared='changed')
    assert(_read_as('dev')['shared'] == 'changed')
    assert(_read_as('root')['dev_secret'] == SECRETS['dev_secret'])             # Others untouched



def test_modify_key_adds_roles_to_an_existing_key(fresh_vault, keys):
    fresh_vault.modify_key(keys['ops'], add=['dev'])                            # ops already has ['ops']
    users = _read_as('root')['keys']
    assert(users[keys['ops']] == ['dev', 'ops'])
    assert(len(users) == 4)
    assert('dev_secret' in _read_as('ops'))



def test_modify_key_adds_a_new_key(fresh_vault, keys):
    fresh_vault.modify_key(keys['outsider'], add=['ops'])
    assert(set(_read_as('outsider')) == VISIBLE['ops'])
    assert({name: set(_read_as(name)) for name in VISIBLE} == VISIBLE)          # Everyone else is unaffected



def test_modify_key_removes_roles_and_then_the_key(fresh_vault, keys):
    fresh_vault.modify_key(keys['both'], remove=['dev'])
    assert(_read_as('root')['keys'][keys['both']] == ['ops'])
    assert(set(_read_as('both')) == VISIBLE['ops'])
    fresh_vault.modify_key(keys['both'], remove=['ops'])                        # No roles left: the key is removed
    assert(keys['both'] not in _read_as('root')['keys'])
    with pytest.raises(PermissionError):
        _as('both').load()



# ---------------------------------------------------------------------------------------------------------------------
# Vault: only root can change it, and a failed save leaves it alone
# ---------------------------------------------------------------------------------------------------------------------

def test_non_root_cannot_save(fresh_vault):
    before = fresh_vault.vault_path().read_bytes()
    vault = _as('dev')
    vault.load()
    with pytest.raises(KeyError):                                               # 'keys' is not visible to dev
        vault.save()
    assert(fresh_vault.vault_path().read_bytes() == before)



def test_non_root_cannot_modify(fresh_vault):
    before = fresh_vault.vault_path().read_bytes()
    with pytest.raises(KeyError):                                               # 'roles' is not visible to dev
        _as('dev').modify(shared='hacked')
    assert(fresh_vault.vault_path().read_bytes() == before)



def test_non_root_cannot_modify_key(fresh_vault, keys):
    before = fresh_vault.vault_path().read_bytes()
    with pytest.raises(KeyError):                                               # 'keys' is not visible to dev
        _as('dev').modify_key(keys['outsider'], add=['root'])
    assert(fresh_vault.vault_path().read_bytes() == before)



def test_failed_save_leaves_the_vault_untouched(fresh_vault):
    ''' A key that is not in the keyring can not be encrypted to, so the save fails. '''
    path = fresh_vault.vault_path()
    before = path.read_bytes()
    with pytest.raises((CmdError, RuntimeError)):
        fresh_vault.modify_key('A' * 40, add=['dev'])
    assert(path.read_bytes() == before)
    assert(list(path.parent.glob('*.tmp')) == [])
    assert('A' * 40 not in _read_as('root')['keys'])