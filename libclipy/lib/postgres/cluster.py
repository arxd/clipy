import psycopg, time, logging
from contextlib import contextmanager, asynccontextmanager
from .connection import Connection
from libclipy.tools.gcloud import get_free_port
from libclipy.tools.docker import Docker
from libclipy.lib.time import Time
from . import pg_version, db_hosts

class Cluster():
    ''' This is a logical connection to a clustered set of postgres database servers.
    It monitors the postgres.kv[b'db_hosts'] value to update the pools a DB uses.
    '''

    def __init__(self, name='', *, hosts=None, time=None):
        from cli import name as project_name
        self.name = f"{project_name}{'-'*bool(name)}{name}"
        self.cxns = {}
        self.cxn_id = 0
        self.hosts = list(hosts or db_hosts.v) # This is kept up-to-date with postgres.key_value[b'db_hosts'] via the topology_watcher
        self.log = logging.getLogger('cluster')
        self.time = time or Time()


    @asynccontextmanager
    async def connect(self, dbname, user='postgres', password='postgres', **modules):
        ''' Create a Connection to a database in the cluster
        '''
        self.cxn_id += 1
        db_cxn = Connection(self, self.cxn_id, dbname, user, password, modules)
        self.cxns[self.cxn_id] = db_cxn
        await db_cxn.update_hosts(self.hosts) # FIXME: choose hosts.  Prioritize localhost for read-only.  Take a random subset.
        try:
            yield db_cxn
        finally:
            del self.cxns[db_cxn.id]
            await db_cxn.close()
    
    
    async def _watch_topology(self, *hosts):
        ''' Connect to one of hosts' databases and watch for topological changes
        '''
        self.log(f"Watch topology: {hosts}")
        async with await psycopg.AsyncConnection.connect(db_uri(*hosts), autocommit=True) as db:
            await db.execute("LISTEN topology_changed")
            while True:
                cur = await db.execute("SELECT value->'db' FROM key_value WHERE key='cluster_topology'")
                if (row := await cur.fetchone()) is None: raise RuntimeError("Missing cluster_topology")
                self.hosts = row[0]
                self.log(f"Topology update", obj=self.hosts)
            # If the master has changed then we need to reconnect
                if hosts[0] != self.hosts[0]: break
            # We are still watching the master, so listen for a change
                async for notify in db.notifies(stop_after=1): break


    async def watch_topology(self):
        ''' This task keeps self.hosts up to date
        '''
        while True:
            try:
                await self._watch_topology(*([self.hosts[0]] if self.hosts else DB.hosts.v))
            except (psycopg.Error, OSError):
                await asyncio.sleep(1+random.random()*2)


    @contextmanager
    def run(self, *, port=0, tmpfs=False):
        volume = f'postgres-{pg_version.v}-{self.name}'
        if not tmpfs: Docker().ensure_volume(volume)
        if not port: port = get_free_port()
        args = ('--tmpfs', '/var/lib/postgresql') if tmpfs else ('-v', f'{volume}:/var/lib/postgresql')
        args = (*args, '-p', f'127.0.0.1:{port}:5432') 
        cmd = 'postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off'*tmpfs
        with Docker().container(*args, f'postgres:{pg_version.v}', env={'POSTGRES_PASSWORD':'postgres'}, cmd=cmd, running_ok=True, name=f'pg-{self.name}') as c:
            if not hasattr(c, 'port'): c.port = port
            yield c


    @contextmanager
    def connect_sync(self, *, dbname='postgres', user='postgres', password='postgres', autocommit=False, timeout=60):
        ''' Get a synchronous connection to the master db
        '''
        cstr = f"postgresql://{user}:{password}@{self.hosts[0]}/{dbname}"
        deadline = time.monotonic() + timeout
        while True:
            try:
                cxn = psycopg.connect(cstr, autocommit=autocommit)
                break
            except psycopg.OperationalError:
                if time.monotonic() > deadline: raise
                time.sleep(0.3)
        try:
            yield cxn
        finally:
            cxn.close()
