from cli import Command, project_root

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
    server.proxy_cache('/font/', 'fonts.gstatic.com')
    server.proxy_cache('/esm/', 'esm.sh')
    server.loc('/ws', f'proxy_pass http://127.0.0.1:{ws_port}', ws=True)
    server.loc('/', 'try_files $uri /index.html')
    nginx.config()
    print(f"http{'s'*bool(tls)}://{san[0]}"+f":{port__p}"*(port__p not in (80,443)))
    return nginx.run().exec()

