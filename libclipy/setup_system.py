import json, tempfile
from cli import Cmd, env_prefix, main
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
        self.path.write_text(json.dumps(self.info))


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



def write_file(path, *lines, chmod='644', mode='w'):
    with open(path, mode) as f:
        f.write('\n'.join(lines)+'\n')
    if chmod is not None: Cmd('chmod', chmod, path).call()



def log_rotation(**files):
    for name, path in files.items():
        lines = [f"{path} {{", 'size 4096k', 'rotate 32', 'compress', 'delaycompress', 'dateext', 'dateformat .%Y-%m-%d-%H%M',
                'postrotate', f'kill -USR1 $(cat /var/run/{name}.pid) >/dev/null 2>&1 || true', 'endscript', '}']
        write_file(f'/etc/logrotate.d/{name}', *lines)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('')



def diable_apt_systemd():
    write_file('/usr/sbin/policy-rc.d', '#!/bin/sh', 'exit 101', chmod='755')



def install_run_service(*, local_root):
    log = local_root.path('stdout.log')
    lines = [
        '[Unit]', 'Description=App Service', 'After=network.target',
        '', '[Service]', 'ExecStart=/usr/local/bin/app run', 'TimeoutStopSec=15s', 'Restart=always',
        f"StandardOutput=truncate:{log}", f"StandardError=truncate:{log}", 
        '', '[Install]', 'WantedBy=multi-user.target'
    ]
    write_file('/etc/systemd/system/app-run.service', *lines)
    Cmd('systemctl', 'daemon-reload').say().call()
    Cmd('systemctl', 'enable', 'app-run.service').say().call()



def freeze_app_source(**env):
    # FIXME : Do different python versions (pyenvs) have compatable bytecode?
    Cmd(main.bin_path/'python', '-m', 'compileall', '-q', '-j', '0', '/opt/app').say().call()
    Cmd('chown', '-R', 'root:app', '/opt/app').say().call()
    Cmd('chmod', '-R', 'u=rX,g=rX,o=', '/opt/app').say().call()
    env['PYTHONDONTWRITEBYTECODE'] = 1
    env = ' '.join(f"{env_prefix[:-1]*k.startswith('_')}{k}={v}" for k,v in env.items())
    write_file('/usr/local/bin/app', '#!/bin/sh', f'exec sudo {env} python3 /opt/app/cli.py "$@"', chmod='755')

