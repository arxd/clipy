from cli import Command, print
from .vault import Vault
from libclipy.tools.gpg import Gpg
from ..time import Time


@Command('.cli')
def vault():
    ''' Manage the vault of secrets for this project.
    '''


@Command()
def create(key=None):
    ''' Create a new vault file.
    '''
    vault = Vault()
    if vault.vault_path.is_file(): raise ValueError(f"Vault already exists: {vault.vault_path}")
    key = Gpg.normalize_fingerprint(key or Gpg().choose_key(private=True))
    now = Time().now()
    vault.secrets = {
        'keys': {key: ['root']},
        'roles': {},
        'created': now.isoformat(),
    }
    vault.save(now)



_short_key = lambda k: f"{k[:4]}...{k[-4:]}"
_user = lambda k, keys=None: '; '.join(u['name'] for u in (keys or Gpg().keys())[k].get('users',[])) or 'No User ID'

@Command()
def ls():
    ''' List the names of secrets that you can see.
    If you have the root role then it also lists users and secret roles.
    '''
    vault = Vault()
    vault.load()
    if 'users' in vault.secrets:
        keys = Gpg().keys()
        print.pretty({_short_key(k):{_user(k,keys):' '.join(roles)} for k,roles in vault.users.items()})
        print.pretty(vault.roles)
    return [s for s in vault.secrets if s not in ('users','roles')]


@Command()
def roles(key=None, /, *, add__a=[], rem__x=[]):
    ''' Add a user or modify their roles.

    Parameters:
        <str> | Choose
            Modify the roles of this key.
        --add -a [str]
            Add these roles.
        --rem -x [str]
            Remove these roles.
            If all roles are removed then the key is removed from the vault.
    '''
    key = Gpg.normalize_fingerprint(key or Gpg().choose_key(private=False))
    for k in Gpg().keys(private=False):
        if k.startswith(key): break
    else: raise ValueError(f"Unknown key: {k}")
    Vault().modify_key(k, add=add__a, remove=rem__x)
    print.pretty({_short_key(k): {_user(k): ' '.join(Vault().users[k])}})



@Command()
def gen_key():
    ''' Generate a new GPG key
    '''
    Gpg().gen_key()


@Command()
def keys(*, private__p=False):
    ''' List gpg keys/users

    Parameters:
        --private -p
            Show private keys.  Otherwise, show public keys.
    '''
    return Gpg().keys(private=private__p)
