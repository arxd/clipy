import logging
from psycopg_pool import AsyncConnectionPool
from .db import DB

class Connection():
    ''' This represents a specific (database, role) connection to the cluster.
    It maintains two pools.  One for read-only connections and the other to the master server for writing.
    The pools are updated by the Cluster when the topology changes.
    '''
    def __init__(self, cluster, id, dbname, user, password, modules):
        self.cluster = cluster
        self.time = self.cluster.time
        self.id = id
        self._uri = lambda host: f"postgresql://{user}:{password}@{host}/{dbname}"
        self.pools = [None]
        self.hosts = ['']
        self.log = cluster.log.derived(f'cxn_{self.id}')
    # Walk the tree of DB modules and parent them to the connection
        for k,v in modules.items():
            if hasattr(self, k): raise ValueError(f"Existing attribute: {k}")
            setattr(self, k, v)        
        def _parent(m):
            for k, v in m.__dict__.items():
                if not isinstance(v, DB): continue
                v.cxn = self
                v.log = m.log.derived(k)
                _parent(v)
        _parent(self)


    def __repr__(self):
        return f"{self._uri('localhost')}{self.hosts}"
    

    async def update_hosts(self, hosts):
        self.log(f"update_hosts {self.hosts} -> {hosts}")
    # First update the master
        if hosts[0] != self.hosts[0]: await self._update_pool(0, hosts[0])
    # Update the read-only connections
        for i in range(1, len(hosts)):
            if i == len(self.hosts):
                self.hosts.append('')
                self.pools.append(None)
            if self.hosts[i] != hosts[i]: await self._update_pool(i, hosts[i])
    # Remove remaining hosts
        for i in range(len(hosts), len(self.hosts)): await self.pools[i].close()
        self.pools[len(hosts):] = []
        self.hosts[len(hosts):] = []


    async def _update_pool(self, i, host):
        self.hosts[i] = host
        pool, self.pools[i] = self.pools[i], AsyncConnectionPool(conninfo=self._uri(host), open=False)
        await self.pools[i].open()
        if pool is not None: await pool.close()


    async def close(self):
        for pool in self.pools:
            if pool is None: continue
            await pool.close()
