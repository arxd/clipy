from cli import Command, Cmd, project_root, main, env_prefix
from config import system, target
from libclipy.core.venv import Venv
from libclipy.lib.setup_system import SetupSystem, disable_apt_systemd, import_gpg_key, install_gpg_25, create_user, mount_swap, install_service, logrotate, oslogin_auto_group, install, build_clipy, local_rsync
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
    name = SetupSystem.name.v
    APT_PACKAGES = 'curl gnupg nginx certbot python3-certbot-nginx'.split(' ')
    SetupSystem().setup(start, stop, git_commit,
        Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive'),
        (disable_apt_systemd, {}),
        (mount_swap, {}),
        #Cmd('apt-get', 'full-upgrade', '-y').env(DEBIAN_FRONTEND='noninteractive'),
        Cmd('apt-get', 'install', '-y', *APT_PACKAGES).env(DEBIAN_FRONTEND='noninteractive'),
        (install_gpg_25, {}),
        (create_user, {'user':name, 'home':f'/var/opt/{name}'}),
        (oslogin_auto_group, {'uv':'sudoers', name:'sudoers', 'www-data':'sudoers'}),
        (logrotate, {'name':f'{name}-run', 'log':f'/var/log/{name}/run.log', 'chown':f':{name}', 'copytruncate':True}),
        (install_service, {'name':f'{name}-run', 'log':f'/var/log/{name}/run.log', 'exe':f'/usr/local/bin/{name} run', 'rotate':f'{name}-run'}),
        (install_nginx_service, {'name':name}),
        'deploy',
        (import_gpg_key, {'user':name, 'home':f'/var/opt/{name}', 'key_name':f'sa_{name}'}),
        'build',
        (local_rsync, {'dest':f'/tmp/build-{name}-www', 'chdir':f'{project_root}/web', 'src':['***']}),
        Cmd('chown', '-R', f'root:www-data', f'/tmp/build-{name}-www'),
        Cmd('chmod', '-R', 'u=rX,g=rX,o=', f'/tmp/build-{name}-www'),
        (build_clipy, {'name':name, '_GPG_HOME': f'/var/opt/{name}/.gnupg', '_SYSTEM': system.v, '_TARGET': '.'.join(target.v), '_LOCAL_ROOT': f'/var/opt/{name}',}),
        'install',
        Cmd('systemctl', 'stop', f'{name}-run', f'{name}-nginx'),
        (install, {'src':f'/tmp/build-{name}', 'dest':f'/opt/{name}'}),
        (install, {'src':f'/tmp/build-{name}-www', 'dest':f'/opt/{name}-www'}),
        'run',
        Cmd('systemctl', 'start', f'{name}-run'), # start them separately or there are logrotate errors
        Cmd('systemctl', 'start', f'{name}-nginx'),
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



@Venv('cli::main', req='aiohttp')
@Command()
async def call(cmd, *, url=None, **kwargs):
    ''' Call the api
    '''
    from server.ws_client import WSClient
    from server import ws_url
    if url is not None: ws_url.v = url
    async with WSClient() as client:
        return await client.call(**{'cmd':cmd, **kwargs})
    print(cmd, kwargs)
