import json, tempfile
from cli import Cmd, env_prefix, project_root, main
from config import local_root
from libclipy.core.errors import CmdError
from pathlib import Path
from datetime import datetime

class SetupSystem():
    # You can add new cmds to the **end** of `CMD` without changing the version.
    # Otherwise change the SETUP_VERSION with any change to CMDS so that you don't accedentally run setup in an incompatable environment.
    version = 0

    def __init__(self):
        self.path = local_root.path('setup_journal.json')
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



def write_file(path, *lines, chmod='644', mode='w', chown=None):
    with open(path, mode) as f:
        f.write('\n'.join(lines)+'\n')
    if chmod is not None: Cmd('chmod', chmod, path).call()
    if chown is not None: Cmd('chown', chown, path).call()



def disable_apt_systemd():
    write_file('/usr/sbin/policy-rc.d', '#!/bin/sh', 'exit 101', chmod='755')



def install_run_service(*, wants=None, mounts=None):
    from libclipy.cli_gcp import gce_exe
    log = local_root.path(f'logs/{gce_exe.v}-run.log', ensure=True)
    after = (wants or []) + ['network.target']
    write_file(f'/etc/systemd/system/{gce_exe.v}-run.service',
        '[Unit]', f'Description={gce_exe.v} Service',
            *(f"RequiresMountsFor={' '.join(mounts or [])}",)*bool(mounts),
            *(f"Wants={' '.join(wants or [])}",)*bool(wants), 
            f"After={' '.join(after)}", '',
        '[Service]', f'ExecStart=/usr/local/bin/{gce_exe.v} run', 'TimeoutStopSec=15s', 'Restart=always',
            f"StandardOutput=truncate:{log}", f"StandardError=truncate:{log}", '',
        '[Install]', 'WantedBy=multi-user.target'
    )
    Cmd('systemctl', 'daemon-reload').say().call()
    Cmd('systemctl', 'enable', f'{gce_exe.v}-run.service').say().call()
# Rotate logs
    write_file(f'/etc/logrotate.d/{gce_exe.v}-run',
        f"{log} {{", 'size 4096k', 'rotate 32', 'compress', 'delaycompress', 'dateext', 'dateformat .%Y-%m-%d-%H%M', '}',
    )
    log.write_text('')



def freeze_app_source(**env):
    from libclipy.cli_gcp import gce_user, gce_exe
    home = f'/home/{gce_user.v}'
    # FIXME : Do different python versions (pyenvs) have compatable bytecode?
    Cmd(main.bin_path/'python', '-m', 'compileall', '-q', '-j', '0', f'{home}/src').say().call()
    Cmd('chown', '-R', f'root:{gce_user.v}', f'{home}/src').say().call()
    Cmd('chmod', '-R', 'u=rX,g=rX,o=', f'{home}/src').say().call()
    env['PYTHONDONTWRITEBYTECODE'] = 1
    env[f'{env_prefix}GPG_HOME'] = f'{home}/.gnupg'
    env = ' '.join(f"{env_prefix[:-1]*k.startswith('_')}{k}={v}" for k,v in env.items())
    write_file(f'/usr/local/bin/{gce_exe.v}', '#!/bin/sh', f'exec sudo {env} python3 {home}/src/cli.py "$@"', chmod='755')



def mount_disk(*, name, path, chown=None):
    while not (blkid := Cmd('blkid', f'/dev/disk/by-id/google-{name}').say().on(2, ',,value','').on(0,'utf8,,').call()):
        Cmd('mkfs.ext4', f'/dev/disk/by-id/google-{name}').say().call()
    uuid = [x for x in blkid.split() if x.startswith('UUID=')][0]
    line = f'{uuid} {path} ext4 defaults 0 2'
    print(blkid)
    print(line)
    write_file('/etc/fstab', line, mode='a')
    Cmd('install', '-d', path).say().call()
    Cmd('systemctl', 'daemon-reload').say().call()
    Cmd('mount', path).say().call()
    if chown: Cmd('chown', chown, path).say().call()
    


def mount_swap(*, size_gb=2):
    Cmd('fallocate', '-l', f'{size_gb}G', '/swapfile').say().call()
    Cmd('chmod', '600', '/swapfile').say().call()
    Cmd('mkswap', '/swapfile').say().call()
    Cmd('swapon', '/swapfile').say().call()
    write_file('/etc/fstab', '/swapfile none swap sw 0 0', 'a')
    Cmd('systemctl', 'daemon-reload').say().call()



def install_gpg_25():
    with tempfile.NamedTemporaryFile(suffix='.gpg') as tmp:
            tmp.close()
            Cmd('curl', '-fsSL', f'https://repos.gnupg.org/deb/gnupg/trixie/gnupg-signing-key.gpg', '-o', tmp.name).say().call()
            Cmd('gpg', '--dearmor', '--yes', '-o', '/usr/share/keyrings/gnupg-keyring.gpg', tmp.name).say().call()
    write_file('/etc/apt/sources.list.d/gnupg.sources',
        'Types: deb',
        'URIs: https://repos.gnupg.org/deb/gnupg/trixie/',
        'Suites: trixie',
        'Components: main',
        'Signed-By: /usr/share/keyrings/gnupg-keyring.gpg',
    )
    Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive').say().call()
    Cmd('apt-get', 'install', '-y', 'gnupg', 'libgcrypt20').say().call()
    Cmd('gpgconf', '--kill', 'all').say().call()



def import_gpg_key():
    from libclipy.tools.gpg import Gpg
    from libclipy.cli_gcp import gce_user
    home = f'/home/{gce_user.v}/.gnupg'
    Cmd('install', '-d', '-m', '700', '-o', gce_user.v, '-g', gce_user.v, home).say().call()
    Cmd('chmod', 'g-s', home).say().call()
    key_file = f'{home}/../gpg_key.asc'
    Gpg(home=home)('--import', key_file).say().call()
    Cmd('rm', key_file).say().call()
    from libclipy.lib.vault.vault import Vault
    Vault(home=home).load()
    