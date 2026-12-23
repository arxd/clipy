import tempfile, os, json
from cli import Command, Cmd, env_prefix
from config import system, target
from pathlib import Path
from libclipy.core.venv import Venv
from libclipy.core.errors import CmdError
from libclipy.lib.setup_system import SetupSystem, diable_apt_systemd, install_run_service, freeze_app_source
from libclipy.cli_nginx import install_nginx_service


@Command(system='cloud')
def setup(*, start=None, stop=None, git_commit=''):
    ''' Setup this project for the `system` that it is running on.
    
    Parameters:
        --start
            Set the first command to start executing
        --stop
            Stop setting up before this command.  By default, setup all commands.
    '''
    from config import local_root
    APT_PACKAGES = 'curl gnupg libaio1t64 nginx certbot python3-certbot-nginx'.split(' ')
    SetupSystem().setup(start, stop, git_commit,
        Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive'),
        (diable_apt_systemd, {}),
        Cmd('apt-get', 'full-upgrade', '-y').env(DEBIAN_FRONTEND='noninteractive'),
        Cmd('apt-get', 'install', '-y', *APT_PACKAGES).env(DEBIAN_FRONTEND='noninteractive'),
        (install_run_service, {}),
        (install_nginx_service, {}),
        'deploy',
        (freeze_app_source, {'_SYSTEM':system.v, '_TARGET':'.'.join(target.v), '_LOCAL_ROOT':local_root.v}),
        'run',
        Cmd('systemctl', 'start', '--all', 'app-*.service'),
    )



@Venv('cli::main', req='aiohttp')
@Command()
async def run(*, port__p=None, only_server=False):
    ''' Run everything the project needs to operate.

    This will be called automatically from the systemd service configuration file when running on the `cloud` system.
    '''
    from .cli_nginx import nginx
    from server.ws_server import WSServer
    if system.v == 'cloud': only_server = True
    server = WSServer(port=(port__p or 9001) if only_server else 0)
    await server.start()
    coro = [server.wait()]
    if not only_server: coro.append(nginx().call_async(port__p=port__p or 443, ws_port=server.port))
    await Cmd.all(*coro)



@Command()
async def call(cmd, **kwargs):
    ''' Call the api
    '''
    from server.ws_client import WSClient
    async with WSClient() as client:
        return await client.call(**{'cmd':cmd, **kwargs})
    print(cmd, kwargs)
