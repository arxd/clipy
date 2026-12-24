import tempfile
from cli import Cmd, ConfigVar, name as project_name


mongo_admin = ConfigVar('mongo_admin The password of the admin account', default='admin')
mongo_monitor = ConfigVar('mongo_monitor The password of the cluster monitor account', default='monitor')
mongo_account = ConfigVar('mongo_account The "name password" used to login to mongo', default=f'app password')
mongo_default_db = ConfigVar('mongo_default_db Default mongo database', default=project_name)


def setup_debian_mongo(*, version, db_name=None, cache_size_gb=0.3):
    from libclipy.lib.setup_system import write_file
# Install gpg key
    with tempfile.NamedTemporaryFile(suffix='.asc') as tmp:
        tmp.close()
        Cmd('curl', '-fsSL', f'https://pgp.mongodb.com/server-{version}.asc', '-o', tmp.name).say().call()
        Cmd('gpg', '--dearmor', '--yes', '-o', f'/usr/share/keyrings/mongodb-server-{version}.gpg', tmp.name).say().call()
    write_file(f'/etc/apt/sources.list.d/mongodb-org-{version}.0.list',
        f'deb [signed-by=/usr/share/keyrings/mongodb-server-{version}.gpg] https://repo.mongodb.org/apt/debian trixie/mongodb-org/{version}.0 main',
    )
    Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive').say().call()
    Cmd('apt-get', 'install', '-y', 'mongodb-org').say().call()
    write_file(f'/etc/mongod.conf',
        'storage:',
        '  dbPath: /var/lib/mongodb',
        '  wiredTiger:',
        '    engineConfig:',
        f'      cacheSizeGB: {cache_size_gb}',
        'systemLog:',
        '  destination: file',
        '  logAppend: true',
        '  path: /var/log/mongodb/mongod.log',
        'net:',
        '  port: 27017',
        '  bindIp: 127.0.0.1',
        'processManagement:',
        '  timeZoneInfo: /usr/share/zoneinfo',
        'security:',
        '  authorization: enabled',
        chmod='600', chown='mongodb:mongodb',
    )
    Cmd('chown', 'mongodb:mongodb', '/var/lib/mongodb').say().call()
    Cmd('systemctl', 'enable', '--now', 'mongod').say().call()
    user, password = mongo_account.v.split(' ')
    script = f'''
        const admin = db.getSiblingDB("admin");
        admin.createUser({{
            user: "admin",
            pwd: "{mongo_admin.v}",
            roles: [{{role: "root", db: "admin"}}]
        }});

        admin.auth("admin", "{mongo_admin.v}");

        admin.createUser({{
            user: "monitor",
            pwd: "{mongo_monitor.v}",
            roles: [{{role: "clusterMonitor", db: "admin"}}]
        }});

        admin.createUser({{
            user: "{user}",
            pwd: "{password}",
            roles: [{{role: "readWrite", db: "{db_name or mongo_default_db.v}"}}]
        }});
    '''
    Cmd('mongosh', '--quiet').say().call(stdin=script)
