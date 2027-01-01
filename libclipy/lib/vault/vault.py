import json
from cli import ConfigVar, project_root
from libclipy.tools.gpg import Gpg
from libclipy.lib.time import Time


class Vault():
    ''' The vault is a encrypted repository of {secret_name:json} secrets.

    A set of user's GPG public key fingerprints are associated with roles using the mapping under the `keys` secret_name.
      'keys': {key_fingerprint:[..roles]}

    Each secret has a list of roles that can see it:
      'roles': {secret_name:[..roles]}

    The `root` role can always see every secret.  A secret with no entry under 'roles' is visible to root only.

    File layout
    -----------
    The vault file is a GPG encrypted *chunk*.  A decrypted chunk is a sequence of 4-byte-big-endian length prefixed parts:

        part 0      utf8 JSON object of {secret_name: value}
        part 1..n   sub chunks, each one a GPG encrypted blob with this same layout

    The outermost chunk is encrypted to every user in 'keys' and holds the secrets that every user may see.  Secrets are
    grouped by *audience* (the exact set of keys allowed to see them) into one chunk per distinct audience, and each chunk
    is nested inside the smallest chunk whose audience is a superset of its own.  Anyone who can read a chunk can therefore
    reach it by walking down from the top.  Loading decrypts what it can and quietly skips the chunks it can not.
    '''
    path = ConfigVar('Vault.path The path to vault file.  This path will be relative to project_root.', default=f'secrets.vault')

    def __new__(self, **kwargs):
        if not hasattr(self, '_instance'): self._instance = self.fresh(**kwargs)
        return self._instance


    def __init__(self, **_): pass


    @classmethod
    def fresh(self, home=None, time=None):
        inst = super().__new__(self)
        inst.secrets = None
        inst.gpg = Gpg(home=home)
        inst.time = time or Time()
        return inst


    def modify(self, roles={}, **secrets):
        ''' Add/change secrets with the given roles.

        roles:   {secret_name: [..roles]} who can see each secret.  Secrets that are not mentioned keep their current
                 roles (or are root only if they are new).
        secrets: {secret_name: json_value}

        Requires being able to read the whole vault (ie. root) and saves the result.
        '''
        self.roles.update(roles)
        self.secrets.update(secrets)
        self.save()


    def modify_key(self, key, *, add=None, remove=None):
        ''' Modify a key's roles.  Setting empty roles removes the key.
        '''
        if roles := (set(self.keys.get(key, [])) | set(add or [])) - set(remove or []):
            self.keys[key] = sorted(roles)
        elif key in self.keys:
            del self.keys[key]
        self.save()
        return key


    def __getitem__(self, key):
        if self.secrets is None: self.load()
        return self.secrets[key]

    def __getattr__(self, key):
        return self[key]


    @classmethod
    def vault_path(self):
        if not self.path.v: raise ValueError(f"Vault.path is not configured, so the vault can't be used")
        return project_root / self.path.v


    def load(self):
        ''' Decrypt the vault, collecting every secret that this user's keys can reach.
        '''
        secrets = {}
        if not self.vault_path().is_file(): raise FileNotFoundError(f"No vault file found: {self.vault_path()}")
        def _decrypt(blob, top=False):
            try:
                data = memoryview(self.gpg.decrypt(blob))
            except:
                if not top: return # Ignore blobs we can't decrypt
                raise PermissionError(f"None of your GPG keys can decrypt {self.vault_path()}.  Export your GPG key and send it to the vault owner.")
        # De-chunk the data
            chunks = []
            while len(data):
                if len(data) < 4: raise ValueError("Truncated vault file")
                size = int.from_bytes(data[:4], byteorder="big", signed=False)
                if len(data) < 4 + size: raise ValueError("Truncated vault file")
                chunks.append(data[4: 4 + size])
                data = data[4 + size:]
        # grab the json and decrypt more chunks
            secrets.update(json.loads(bytes(chunks[0]).decode('utf8')))
            for sub in chunks[1:]: _decrypt(sub)
    # Decrypt the whole vault file
        _decrypt(self.vault_path().read_bytes(), top=True)
        self.secrets = secrets # Only set once everything has loaded


    def _plan(self):
        ''' Partition the secrets into one chunk per distinct audience and nest the chunks.

        Returns (top, chunks) where chunks is {audience: {name: value, None:sub_chunks}} and top is the root audience.
        '''
        top = frozenset(self.keys)
    # Map audiences (a set of keys) to the set of secrets common to them all.
        chunks = {top: {None:[]}}
        for name, value in self.secrets.items():
            roles = set(self.roles.get(name, ())) | {'root'}
            audience = frozenset(fpr for fpr, user_roles in self.keys.items() if roles & set(user_roles))
            chunks.setdefault(audience, {None:[]})[name] = value
    # Sort the chunks by audience size so we can put smaller chunks in larger ones.
        aud = sorted(chunks, key=lambda x: (len(x), sorted(x))) # Add sorted(x) to keep it deterministic
    # Keep putting the smallest audience chunk into the smallest superset until we only have the `top` set left
        for i in range(len(aud)-1):
            for aud_big in aud[i+1:]:
                if aud[i] - aud_big: continue
                chunks[aud_big][None].append(aud[i])
                break
        return top, chunks


    def save(self):
        ''' Partition the secrets into a minimal set of encrypted chunks that are progressivly decrypted by role
        '''
        self.keys # Ensure the vault is loaded and we are root
        self.secrets['modified'] = self.time.now().isoformat()
        self.secrets.setdefault('created', self.secrets['modified'])
        top, chunks = self._plan()
    # Encrypt a chunk for audience
        def _seal(aud):
            subs = [_seal(a) for a in chunks[aud].pop(None)]
            subs.insert(0, json.dumps(chunks[aud], sort_keys=True).encode('utf8'))
            raw = bytearray()
            for sub in subs: raw += len(sub).to_bytes(4, byteorder='big', signed=False) + sub
            blob = self.gpg.encrypt(raw, *sorted(aud))
            if not blob: raise RuntimeError(f"Failed to encrypt a vault chunk for {sorted(aud)}")
            return blob
    # Encrypt everything before touching the file so a failure can not damage the vault
        self.vault_path().parent.mkdir(parents=True, exist_ok=True)
        tmp = self.vault_path().with_suffix('.tmp')
        tmp.write_bytes(_seal(top))
        tmp.replace(self.vault_path())



class Secret():
    def __init__(self, key, default=None):
        self.key = key
        self.default = default

    def __repr__(self):
        return f"Secret({self.key!r}{(', '+repr(self.default))*(self.default is not None)})"
    
    def computed_value(self):
        try:
            return Vault()[self.key]
        except Exception:
            if self.default is None: raise
            return self.default
