import json, tempfile
from cli import Cmd, ConfigVar, env_prefix, project_root, main, name as project_name
from pathlib import Path
from datetime import datetime

class SetupSystem():
    ''' This class manages the setup and installation of a cloud system

    You can add new cmds to the **end** of `CMD` without changing the version.
    Otherwise change the SETUP_VERSION with any change to CMDS so that you don't accedentally run setup in an incompatable environment.
    '''
    version = 0
    name = ConfigVar('SetupSystem.name The name of the clipy executable, user, and various directories /var/opt/setup/{name} /var/opt/{name}, ~/{name} etc.', default=project_name)
    gpg_keys = ConfigVar('SetupSystem.gpg_keys A list of secret gpg keys in the vault that need to be available on the system', cast='split', default='')


    @classmethod
    def setup_path(self):
        return Path(f'/var/opt/setup/{SetupSystem.name.v}')

    
    def __init__(self):
        self.path = self.setup_path()/'setup_journal.json'
        try:
            self.info = json.loads(self.path.read_text(encoding='utf8'))
        except FileNotFoundError:
            self.info = {'version':SetupSystem.version, 'runs':[]}
        if self.info['version'] != SetupSystem.version:
            raise ValueError(f"This instance has already been setup with conflicting version {SetupSystem.version}: {self.info}")


    def save(self):
        self.path.write_text(json.dumps(self.info, indent=2)+'\n')


    def setup(self, start, stop, commit, *cmds):
        print(f"Setup {start}->{stop}", end='')
        start = self.to_idx(cmds, start, self.info['runs'][-1]['stop'] if self.info['runs'] else 0)
        stop = self.to_idx(cmds, stop, len(cmds))
        self.info['runs'].append({'commit':commit, 'start':start, 'when':datetime.now().isoformat(), 'stop':start})
        self.save()
        print(f"({start}->{stop})")
    # Run commands from the checkpoint
        for cmd in cmds[start:stop]:
            if isinstance(cmd, Cmd):
                cmd().say().call()
            elif not isinstance(cmd, str):
                cmd[0](**cmd[1])
            self.info['runs'][-1]['stop'] += 1
            self.save()


    def to_idx(self, cmds, pos, if_none):
        if pos is None: return if_none
        try:
            return int(pos)
        except:
            return cmds.index(pos)



def write_file(path, lines, chmod='644', mode='w', chown=None):
    print(f"write_file({str(path)!r})")
    with open(path, mode) as f:
        f.write('\n'.join(lines)+'\n')
    if chmod is not None: Cmd('chmod', chmod, path).call()
    if chown is not None: Cmd('chown', chown, path).call()



def local_rsync(dest, src, chdir=None):
    from libclipy.tools.rsync import Rsync
    Cmd('rm', '-rf', dest).call()
    Rsync(chdir=chdir or project_root).sync(dest, *src, local=True)



def ensure_file_sections(path, comment='#', **set_lines):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    ranges = ({},{})
# Find existing lines
    for lno, line in enumerate(lines):
        if not line.lstrip().startswith(comment): continue
        parts = line.strip().split()
        if parts[1] in ('begin','end') and parts[2] in set_lines:
            ranges[parts[1]=='end'][parts[2]] = lno
# Replace in reverse order
    for grp, l0 in sorted(ranges[0].items(), key=lambda x:-x[1]): lines[l0+1:ranges[1][grp]] = set_lines[grp]
# Create non-existant groups
    for grp, grp_lines in set_lines.items():
        if grp in ranges[0]: continue
        lines += [f'{comment} begin {grp}', *grp_lines, f'{comment} end {grp}']
# write the lines
    Path(path).write_text('\n'.join(lines)+'\n', encoding="utf-8")



def oslogin_auto_group(**grps):
    ensure_file_sections('/etc/pam.d/sshd', oslogin_auto_group=[
        f'session optional pam_exec.so /usr/local/bin/oslogin_auto_group {grp} {permission}'
        for grp, permission in grps.items()
    ])



def create_user(user, home=None, mode='750'):
    Cmd('useradd', '--no-create-home', '--system', '--user-group', '--shell', '/sbin/nologin', '--home-dir', home or '/', user).say().call()
    if home: Cmd('install', '-d', '-m', mode, '-o', user, '-g', user, home).say().call()



def disable_apt_systemd():
    write_file('/usr/sbin/policy-rc.d', ['#!/bin/sh', 'exit 101'], chmod='755')



def logrotate(name, log, chmod='750', copytruncate=False, sigusr=None, chown=None):
    usr, grp = (chown or ':').split(':')
    usr, grp = (usr or 'root'), (grp or 'root')
    Cmd('install', '-d', '-m', chmod, '-o', usr, '-g', grp, Path(log).parent).say().call()
    write_file(f'/etc/logrotate.d/{name}',[
        f"{log} {{",
        'size 4096k', f'rotate 999999',
        *('copytruncate',)*copytruncate,
        'delaycompress', 'compress',
        'missingok', 'notifempty',
        'dateext', 'dateformat .%Y-%m-%d-%H%M%S',
        *('postrotate', f"kill -USR1 $(cat {sigusr}) >/dev/null 2>&1 || true", 'endscript')*bool(sigusr),
        '}',
    ])



def install_service(name, exe, wants=None, after=None, mounts=None, log=None, rotate=None):
    if after is None: after = (wants or []) + ['network.target']
    write_file(f'/etc/systemd/system/{name}.service', [
        '[Unit]', f'Description={name} service',
            *(f"RequiresMountsFor={' '.join(mounts or [])}",)*bool(mounts),
            *(f"Wants={' '.join(wants or [])}",)*bool(wants), 
            f"After={' '.join(after)}", '',
        '[Service]', f'ExecStart={exe}', 'TimeoutStopSec=30s', 'Restart=always',
            *(f"StandardOutput=append:{log}", f"StandardError=append:{log}")*bool(log),
            *(f"ExecStartPre=+/usr/sbin/logrotate -f /etc/logrotate.d/{rotate}",)*bool(rotate),
            '',
        '[Install]', 'WantedBy=multi-user.target'
    ])
    Cmd('systemctl', 'daemon-reload').say().call()
    Cmd('systemctl', 'enable', f'{name}.service').say().call()
    


def install(src, dest):
    Cmd('rm', '-rf', dest).say().call()
    Cmd('mv', src, dest).say().call()
    



def mount_disk(name, path, chown=None):
    while not (blkid := Cmd('blkid', f'/dev/disk/by-id/google-{name}').say().on(2, ',,value','').on(0,'utf8,,').call()):
        Cmd('mkfs.ext4', f'/dev/disk/by-id/google-{name}').say().call()
    uuid = [x for x in blkid.split() if x.startswith('UUID=')][0]
    line = f'{uuid} {path} ext4 defaults 0 2'
    print(blkid)
    print(line)
    ensure_file_sections('/etc/fstab', **{name:[line]})
    Cmd('install', '-d', path).say().call()
    Cmd('systemctl', 'daemon-reload').say().call()
    Cmd('mount', path).say().call()
    if chown: Cmd('chown', chown, path).say().call()
    


def mount_swap(size_gb=2):
    ensure_file_sections('/etc/fstab', swap=['/swapfile none swap sw 0 0'])
    Cmd('fallocate', '-l', f'{size_gb}G', '/swapfile').say().call()
    Cmd('chmod', '600', '/swapfile').say().call()
    Cmd('mkswap', '/swapfile').say().call()
    Cmd('swapon', '/swapfile').say().call()
    Cmd('systemctl', 'daemon-reload').say().call()



def install_gpg_25():
    with tempfile.NamedTemporaryFile(suffix='.gpg') as tmp:
            tmp.close()
            Cmd('curl', '-fsSL', f'https://repos.gnupg.org/deb/gnupg/trixie/gnupg-signing-key.gpg', '-o', tmp.name).say().call()
            Cmd('gpg', '--dearmor', '--yes', '-o', '/usr/share/keyrings/gnupg-keyring.gpg', tmp.name).say().call()
    write_file('/etc/apt/sources.list.d/gnupg.sources', [
        'Types: deb',
        'URIs: https://repos.gnupg.org/deb/gnupg/trixie/',
        'Suites: trixie',
        'Components: main',
        'Signed-By: /usr/share/keyrings/gnupg-keyring.gpg',
    ])
    Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive').say().call()
    Cmd('apt-get', 'install', '-y', 'gnupg', 'libgcrypt20').say().call()
    Cmd('gpgconf', '--kill', 'all').say().call()



def import_gpg_key(home, user, key_name):
    from libclipy.tools.gpg import Gpg
    from libclipy.lib.vault.vault import Vault
    src_key = f'{project_root}/../{key_name}.asc'
    have_key = Path(home)/f'.gnupg/{key_name}.asc'
    if not have_key.is_file() or Cmd('cmp', '-s', have_key, src_key).on([0,1], 'null,null,code').call():
        Cmd('rm', '-rf', have_key.parent).say().call()
        Cmd('install', '-d', '-m', '700', '-o', user, '-g', user, have_key.parent).say().call()
        Gpg(home=have_key.parent)('--import', src_key).say().call()
        Cmd('mv', src_key, have_key).say().call()
        Vault(home=have_key.parent).load()
    else:
        Cmd('rm', src_key).say().call()



def build_clipy(name, **env):
    from libclipy.lib.vault.vault import Vault
    env = {(f'{env_prefix}{k[1:]}' if k[0]=='_' else k): v for k,v in env.items()}
    tmp = f'/tmp/build-{name}'
# Copy files to the tmp directory
    src = ['libclipy/***', 'server/**', 'config.py', 'cli.py']
    if Vault.path.v: src.append(Vault.vault_path().relative_to(project_root))
    local_rsync(tmp, src)
# Compile
    Cmd(main.bin_path/'python', '-m', 'compileall', '-q', '-j', '0', tmp).say().call()
    Cmd('chown', '-R', f'root:{name}', tmp).call()
    Cmd('chmod', '-R', 'u=rX,g=rX,o=', tmp).call()
# Build the venvs
    Cmd('install', '-d', '-o', name, '-g', name, '-m', '2775', Path(env[f'{env_prefix}LOCAL_ROOT'])/'.python').say().call() # FIXME: use the proper venv_path
    Cmd(f'{tmp}/cli.py', 'venv').env(**env).say().call()
# Make sure all users in the `name` group can run the script sudo
    write_file(f'/etc/sudoers.d/{name}-clipy', [f'%{name} ALL=(root) NOPASSWD: /opt/{name}/cli.py'], chmod='440')
# Create a script to proxy the needed environment variables
    write_file(f'/usr/local/bin/{name}', ['#!/bin/sh', f'exec sudo -E {" ".join(k+"="+str(v) for k,v in env.items())} /opt/{name}/cli.py "$@"'], chmod='755')
