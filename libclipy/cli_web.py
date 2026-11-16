from cli import Command, Venv, ConfigVar

hostname = ConfigVar('Nginx.hostname The default hostname to use when one is not given in a server() declaration', default='')

@Command()
def nginx(hostname='', *, tls=False):
    ''' Run nginx

    Parameters:
        <str> --hostname <str> | _:8080
            Which hostname:port to listen to.  Examples:  localhost:8080  _:80
        --tls
            Ensure a localhost certificate and run with https.
            If port is 80 then it will redirect to 443.
    '''
    import socket
    from libclipy.tools.nginx import Nginx
    name, port = (*hostname.split(':'), '8080')[:2]
    san = [name or '_']
    nginx = Nginx()
    if tls:
        san += [socket.gethostname(), 'dev.localhost', 'localhost']
        if san[0] == '_' or san[0] in san[1:]: san = san[1:]
        tls = nginx.prefix/'local_cert'
        from libclipy.tools.openssl import OpenSSL
        OpenSSL().ensure_server_cert(tls, san=san)
        if port == '80':
            nginx.http_to_https()
            port = '443'
    server = nginx.server(name=san, port=port, cert=tls, root='web')
    nginx.cors(*san)
    server.proxy_cache('/font/', 'fonts.gstatic.com')
    server.proxy_cache('/esm/', 'esm.sh')
    server.loc('/ws', 'proxy_pass http://127.0.0.1:8001', ws=True)
    server.loc('/', 'try_files $uri /index.html')
    nginx.config()
    print(f"http{'s'*bool(tls)}://{'localhost' if san[0] == '_' else san[0]}"+f":{port}"*(port not in ('443','80')))
    return nginx.run().exec()



@Venv('cli::main', req='aiohttp')
@Command()
def server():
    ''' Run the websocket server
    '''
    from .web.ws import Server
    Server().run(port=8001)
