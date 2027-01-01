from cli import Command, print
from libclipy.tools.gpg import Gpg
from .vault import Vault


@Command('.cli')
def vault():
    ''' Manage the vault of secrets for this project.
    '''


@Command()
def create(key=None):
    ''' Create a new vault file.
    '''
    vault = Vault()
    if vault.vault_path().is_file(): raise ValueError(f"Vault already exists: {vault.vault_path()}")
    key = Gpg.normalize_fingerprint(key or Gpg().choose_key(private=True))
    vault.secrets = {
        'keys': {key: ['root']},
        'roles': {},
    }
    vault.save()


def _root_vault():
    vault = Vault()
    vault.load()
    if not 'keys' in vault.secrets: raise PermissionError(f"You don't have permission to modify the vault")
    return vault


_short_key = lambda k: f"{k[:4]}...{k[-4:]}"
_user = lambda k, keys=None: '; '.join(u['name'] for u in (keys or Gpg().keys())[k].get('users',[])) or 'No User ID'

def _show_until_keypress(text):
    ''' Show text on the terminal's alternate screen (no scrollback), wait for a key, then wipe it.
    Talks to /dev/tty directly so the text can't end up in a pipe or a redirected file.
    '''
    import termios, tty
    with open('/dev/tty', 'w', encoding='utf8') as out, open('/dev/tty', 'rb', buffering=0) as keyboard:
        old = termios.tcgetattr(keyboard)
        try:
            tty.setcbreak(keyboard.fileno()) # One keypress, no echo.  Drops anything typed ahead
            out.write(f'\033[?1049h\033[2J\033[H{text}\n\nPress any key to hide')
            out.flush()
            keyboard.read(1)
        finally:
            out.write('\033[2J\033[H\033[?1049l') # Clear, then return to the normal screen
            out.flush()
            termios.tcsetattr(keyboard, termios.TCSAFLUSH, old) # Also drops the rest of multi-byte keys



@Command()
def ls(key=None):
    ''' List the names of secrets that you can see.
    If you have the root role then it also lists user keys and secret roles.

    Parameters:
        key | None
            If you pass a specific key then it will be shown (temporarily) on the console
    '''
    import json
    vault = Vault()
    vault.load()
    if key is None:
        if 'keys' in vault.secrets:
            keys = Gpg().keys()
            print.pretty({_short_key(k):{_user(k,keys):' '.join(roles)} for k,roles in vault.keys.items()})
            print.pretty({'created':vault.created, 'modified':vault.modified})
            return vault.roles
        return [s for s in vault.secrets if s not in ('keys','roles','created','modified')]
    v = vault[key]
    _show_until_keypress(v if isinstance(v, str) else json.dumps(v, indent=2, ensure_ascii=False))



@Command()
def set(name, *, role__r=[], bytes__b=0, clipboard__c=False, no_value=False, file__f=None):
    ''' Set a secret key.

    If no special password, bytes, or key is requested then a prompt lets you type in the value.

    Parameters:
        <str> --name <str>
            The name of the secret
        --role -r [str]
            Zero or more roles to set.  If none are given then only root can see it.
        --bytes -b <int>
            Set a base64-encoded random number of bytes.  Uses altchars=b'-_'
        --clipboard -c
            Use the value on the clipboard (and then clears the clipboard)
        --file -f <path>
            A path to a file.  The file will read as binary and stored base64 encoded.  Uses altchars=b'-_'
        --no-value
            Only change the roles, not the value (the secret must already exist)
    '''
    import getpass, secrets
    vault = _root_vault()
    if no_value: return vault.modify(roles={name:role__r})
    if clipboard__c:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        value = root.clipboard_get()
        root.clipboard_clear()
        root.update()
        root.destroy()
    elif file__f:
        from pathlib import Path
        import base64
        value = base64.b64encode(Path(file__f).read_bytes(), altchars=b'-_').decode('ascii')
    elif bytes__b:
        value = secrets.token_urlsafe(bytes__b)
    else:
        value = getpass.getpass(f'Enter value for {name!r}: ')
    vault.modify(roles={name:role__r}, **{name:value})



@Command()
def roles(key=None, /, *, add__a=[], rem__x=[], private__p=None):
    ''' Add a user or modify their roles.

    Parameters:
        <str> | Choose
            Modify the roles of this key.
        --add -a [str]
            Add these roles.
        --rem -x [str]
            Remove these roles.
            If all roles are removed then the key is removed from the vault.
        --private -p <str>
            Save the private key in this secret
    '''
    vault = _root_vault()
    key = Gpg.normalize_fingerprint(key or Gpg().choose_key(private=bool(private__p)))
    for k in Gpg().keys(private=bool(private__p)):
        if k.startswith(key): break
    else: raise ValueError(f"Unknown key: {key}")
    vault.modify_key(k, add=add__a, remove=rem__x)
    if private__p:
        vault.modify(roles={private__p:add__a}, **{private__p:Gpg()('--armor', '--export-secret-keys', k).call('utf8,')})
    try:
        print.pretty({_short_key(k): {_user(k): ' '.join(Vault().keys[k])}})
    except KeyError:
        print.pretty({_short_key(k): {_user(k):'Not in the vault'}})


@Command()
def gen_key(uid=None, *, expires__e='3y', no_pw=False):
    ''' Generate a new GPG key

    Properties:
        <str> --uid <str> | None
            An optional User ID. e.g. Name <email>
            If not given then you will be prompted for a name.
        --expires -e <str> | 3y
            When the public key should expire: e.g.  3y | never
        --no-pw
            No passphrase for the key
    '''
    Gpg().gen_key(uid=uid, expires=expires__e, passphrase=not no_pw)



@Command()
def keys(*, private__p=False):
    ''' List gpg keys/users

    Parameters:
        --private -p
            Show private keys.  Otherwise, show public keys.
    '''
    return Gpg().keys(private=private__p)



@Command()
def share(import_key=None):
    ''' Export your public key to send to someone else, or import their public key.

    Parameters:
        <str> | None
            Give the other user's public key (wrapped in "quotes") to import it.
            If not given then your key will be exported.
    '''
    if import_key is None:
        Gpg()('--armor', '--export', Gpg().choose_key(private=True, prompt="Export public key: ")).say().call()
    else:
        Gpg()('--import').call(stdin=import_key)

