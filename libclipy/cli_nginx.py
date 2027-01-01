from cli import Command, project_root, Cmd
from config import hostname
from libclipy.tools.nginx import Nginx


def _nginx_config(nginx, server, ws_port):
    server.proxy_cache('/font/', 'fonts.gstatic.com')
    server.proxy_cache('/esm/', 'esm.sh')
    server.loc('/ws', f'proxy_pass http://127.0.0.1:{ws_port}', ws=True)
    server.loc('/', 'try_files $uri /index.html')


@Command()
def nginx(*, port__p=443, tls=True, ws_port=9001):
    ''' Run nginx

    Parameters:
        --port -p <int> | 443
            The port to listen on
        --tls | True
            Use server ssl.
            If the port is 443 then 80 will be redirected to it.
    '''
    import socket
    from libclipy.tools.openssl import OpenSSL
    nginx = Nginx()
    san = [socket.gethostname(), 'dev.localhost', 'localhost']
    if tls:
        tls = nginx.prefix/'local_cert'
        OpenSSL().ensure_server_cert(tls, san=san)
        if port__p == 443: nginx.http_to_https()
    nginx.cors(*san)
    server = nginx.server(name=san, port=port__p, cert=tls, root=project_root/'web')
    _nginx_config(nginx, server, ws_port)
    nginx.config()
    print(f"http{'s'*bool(tls)}://{san[0]}"+f":{port__p}"*(port__p not in (80,443)))
    return nginx.run().exec()



@Command(system='cloud')
def service_nginx():
    ''' Run nginx as a service
    '''
    from libclipy.lib.setup_system import SetupSystem
    name = SetupSystem.name.v
    nginx = Nginx(user=f'user nobody www-data', temp='/tmp', log_format='prod', log=f'/var/log/{name}/nginx.log', pid=f'/var/run/{name}/nginx.pid')
    nginx.cors(hostname.v)
    server = nginx.server(name=[hostname.v], port=8080, root=f'/opt/{name}-www')
    _nginx_config(nginx, server, 9001)
    nginx.config()
    return nginx.run().exec()



def install_nginx_service(*, name):
    from libclipy.lib.setup_system import logrotate, install_service
    install_service(name=f'{name}-nginx', exe=f'/usr/local/bin/{name} service-nginx', after=['network-online.target', 'remote-fs.target', 'nss-lookup.target'], rotate=f'{name}-nginx')
    Cmd('install', '-d', '-m', 750, '-o', 'root', '-g', name, f'/var/run/{name}').say().call()
    logrotate(name=f'{name}-nginx', log=f'/var/log/{name}/nginx.log', sigusr=f'/var/run/{name}/nginx.pid', chown=f':{name}')
    