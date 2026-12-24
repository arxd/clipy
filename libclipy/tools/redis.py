from cli import Cmd, ConfigVar

redis_account = ConfigVar('redis_account The "name password" used to login to redis', default='app password')


def setup_debian_redis(*, max_memory_mb=150):
    from libclipy.lib.setup_system import write_file
# Install gpg key
    Cmd('apt-get', 'install', '-y', 'redis-server').say().call()
    user, password = redis_account.v.split(' ',1)
    write_file(f'/etc/redis/redis.conf',
        'appendonly yes',
        'user default off',
        'maxmemory-policy allkeys-lru',
        f'maxmemory {max_memory_mb}mb',
        f'user {user} on >{password} ~* &* +@all',
        chmod='600', chown='redis:redis',
    )
    Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive').say().call()
    Cmd('systemctl', 'enable', 'redis-server').say().call()
