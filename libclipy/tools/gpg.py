import re, os
from cli import ConfigVar, Cmd
from .sys_tool import SysTool
from collections import namedtuple


class _KeyParser():
    
    def __init__(self, keys):
        self.cur = [{'sub_keys':keys}]

    def __enter__(self):
        return self

    def __exit__(self, *_, pop=1):
        while len(self.cur) > pop:
            k = self.cur.pop()
            self.cur[-1].setdefault('sub_keys', {})
            self.cur[-1]['sub_keys'][k['fpr']] = k

    def update(self, parts):
        if parts[0] in ('sec', 'pub', 'ssb', 'sub'):
            data = {k:v for k,v in dict(zip(('kind', 'validity', 'key_len', 'pub_algo', 'key_id', 'creat', 'expire', 'cert', 'trust', 'user_id', 'caps', 'iss'), parts)).items() if v}
            if parts[0] in ('sec','pub'): self.__exit__()
            elif len(self.cur) > 2: self.__exit__(pop=2)
            self.cur.append(data)
        elif parts[0] == 'fpr': self.cur[-1]['fpr'] = parts[9]
        elif parts[0] == 'uid': self.cur[-1]['users'] = self.cur[-1].get('users',[]) + [{'name':parts[9], 'user_id':parts[7]}]



class Gpg(SysTool):
    version_probe = r'^.*gpg .*?(?P<v0>\d+)\.(?P<v1>\d+)\.(?P<v2>\d+).*$'
    cmd = ConfigVar('Gpg.cmd The path to the gpg executable', default='gpg')
    version = ConfigVar('Gpg.version The desired config version for aws', default='2.5')

    re_name = re.compile(r'(.*?)<(.*)>')

    @classmethod
    def install_help_macos(self):
        return ['$ brew install gnupg',
                '$ mkdir -p ~/.gnupg && echo "pinentry-program $(which pinentry-tty)" >> ~/.gnupg/gpg-agent.conf',
                '$ gpgconf --kill gpg-agent']


    @classmethod
    def normalize_fingerprint(self, fpr):
        return fpr.replace(' ', '').upper() if fpr else None


    def __init__(self, *, home=None):
        self.home = home


    def gen_key(self):
        return self('--gen-key', '--allow-freeform-uid').say().call()


    def export_key(self, email, fname):
        return self('--yes', '--armor', '--output', fname, '--export', email).say().call()

    
    def import_key(self, fname):
        for line in self('--with-colons', '--import-options', 'show-only', '--keyid-format', 'long', '--import', fname).call('lines'):
            if line.startswith('pub'):
                key_id = line.split(':')[4]
            if line.startswith('uid'):
                line = line.split(':')
                usr_hash = line[7]
                usr_name = line[9]
        if self('--list-keys', key_id).on(True, ',,code').call():
            self('--import', fname).say(f"Importing key for user: {usr_name}").call()
        me = bool(self('--list-secret-keys', key_id).say().call())
        name, email = Gpg.re_name.match(usr_name).groups()
        return User(name=name.strip(), email=email, me=me, key=key_id)


    def keys(self, private=False):
        keys = {}
        with _KeyParser(keys) as parser:
            for line in self('--list-secret-keys' if private else '--list-keys', '--with-colons').call('lines'):
                parser.update(line.split(':'))
        return keys
    

    def encrypt(self, data, *recipients, sign=None):
        cmd = ['--encrypt', '--require-pqc-encryption']
        if sign: cmd += ['--sign', '--local-user', sign]
        for name in recipients: cmd += ['--recipient', name]
        return self._gpg_tty(self(*cmd, '--output', '-')).call('bin,null', stdin=data)


    def decrypt(self, data):
        return self._gpg_tty(self('--decrypt', '--output', '-')).call('bin,null', stdin=data)


    def _gpg_tty(self, cmd):
        for fd in (2, 1, 0):
            if os.isatty(fd): return cmd.env(GPG_TTY=os.ttyname(fd))
        return cmd
    

    def choose_key(self, *, private, prompt=None):
        from cli import print
        options = [(fp, '; '.join(u['name'] for u in k.get('users', [])) or '(no user id)') for fp, k in self.keys(private=private).items()]
        if private: options.append(('', 'Create a new key'))
        if not options: raise LookupError("No suitable GPG keys found in the keyring")
        print.pretty({f'{i+1}.':{f"{k[0][:4]}...{k[0][-4:]}":k[1]} for i, k in enumerate(options)})
        print.ln()
        while True:
            try:
                choice = int(input(prompt or 'Choose a key: ').strip())
                if 1 <= choice <= len(options): break
            except ValueError: continue
        if not options[choice-1][0]:
            self.gen_key()
            return self.choose_key(private=private, prompt=prompt)
        return options[choice-1][0]


    def kill_agent(self):
        cmd = Cmd('gpgconf', '--kill', 'gpg-agent')
        return cmd if self.home is None else cmd.env(GNUPGHOME=self.home)
        

    def __call__(self, *args, **kwargs):
        cmd = Cmd(self.cmd.v, *args, **kwargs)
        return cmd if self.home is None else cmd.env(GNUPGHOME=self.home)
