from cli import Command, project_root, Cmd
from config import local_root, hostname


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
    from libclipy.tools.nginx import Nginx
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
    from libclipy.tools.nginx import Nginx
    nginx = Nginx(user='user app app', log=local_root.path('logs/nginx.log'))
    nginx.cors(hostname.v)
    server = nginx.server(name=[hostname.v], port=8080, root=project_root/'web')
    _nginx_config(nginx, server, 9001)
    nginx.config()
    return nginx.run().exec()



def install_nginx_service():
    from libclipy.lib.setup_system import write_file
    log = local_root.path('logs/nginx.log', ensure=True)
    lines = [
        '[Unit]','Description=App Nginx', 'After=network-online.target remote-fs.target nss-lookup.target', '',
        '[Service]', 'ExecStart=/usr/local/bin/app service-nginx', 'TimeoutStopSec=15s', 'Restart=always', '',
        '[Install]', 'WantedBy=multi-user.target'
    ]
    write_file('/etc/systemd/system/app-nginx.service', *lines)
    Cmd('systemctl', 'daemon-reload').say().call()
    Cmd('systemctl', 'enable', 'app-nginx.service').say().call()
# Rotate logs
    write_file(f'/etc/logrotate.d/app-nginx',
        f"{log} {{", 'size 4096k', 'rotate 32', 'compress', 'delaycompress', 'dateext', 'dateformat .%Y-%m-%d-%H%M',
                    'postrotate', f"kill -USR1 $(cat {local_root.path('nginx/nginx.pid')}) >/dev/null 2>&1 || true", 'endscript', '}',
    )
    log.write_text('')
