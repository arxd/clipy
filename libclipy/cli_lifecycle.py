from cli import Command, Cmd
from config import system, target
from libclipy.core.venv import Venv
from libclipy.lib.setup_system import SetupSystem, disable_apt_systemd, install_run_service, freeze_app_source, import_gpg_key, install_gpg_25
from libclipy.cli_nginx import install_nginx_service


@Command(system='cloud')
def setup(*, start=None, stop=None, git_commit=''):
    ''' Setup this project for the `system` that it is running on.
    
    Parameters:
        --start <int | str>
            Set the first command to start executing
        --stop <int | str>
            Stop setting up before this command.  By default, setup all commands.
        --git-commit <str>
            This is kept in the setup_journal.log to identify which git commit called setup.
    '''
    from config import local_root
    from libclipy.cli_gcp import gce_exe
    APT_PACKAGES = 'curl gnupg libaio1t64 nginx certbot python3-certbot-nginx'.split(' ')
    SetupSystem().setup(start, stop, git_commit,
        Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive'),
        (disable_apt_systemd, {}),
        Cmd('apt-get', 'full-upgrade', '-y').env(DEBIAN_FRONTEND='noninteractive'),
        Cmd('apt-get', 'install', '-y', *APT_PACKAGES).env(DEBIAN_FRONTEND='noninteractive'),
        (install_gpg_25, {}),
        (import_gpg_key, {}),
        (install_run_service, {}),
        (install_nginx_service, {}),
        'deploy',
        (freeze_app_source, {'_SYSTEM':system.v, '_TARGET':'.'.join(target.v), '_LOCAL_ROOT':local_root.v}),
        'run',
        Cmd('systemctl', 'start', '--all', f'{gce_exe.v}-*.service'),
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
