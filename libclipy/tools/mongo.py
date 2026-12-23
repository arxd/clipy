import tempfile
from cli import Cmd


def setup_debian_mongo(*, version):
    from libclipy.lib.setup_system import write_root_file
# Install gpg key
    with tempfile.NamedTemporaryFile(suffix='.asc') as tmp:
        tmp.close()
        Cmd('curl', '-fsSL', f'https://pgp.mongodb.com/server-{version}.asc', '-o', tmp.name).say().call()
        Cmd('gpg', '--dearmor', '--yes', '-o', f'/usr/share/keyrings/mongodb-server-{version}.gpg', tmp.name).say().call()
    write_root_file(f'/etc/apt/sources.list.d/mongodb-org-{version}.0.list',
        f'deb [signed-by=/usr/share/keyrings/mongodb-server-{version}.gpg] https://repo.mongodb.org/apt/debian trixie/mongodb-org/{version}.0 main',
    )
    Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive').say().call()
    Cmd('apt-get', 'install', '-y', 'mongodb-org').say().call()
    Cmd('systemctl', 'enable', 'mongod').say().call()
