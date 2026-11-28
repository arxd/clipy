import asyncio
from cli import Command, Venv

__venv__ = Venv('cli::main', req='psycopg[binary,pool]')

@Command('.cli_sql')
def sql():
    ''' Postgresql interface
    '''


@Command()
async def run(name='', *, port__p=0):
    ''' Run the postgres server

    Parameters:
        <str> --name <str>
            The volume name containing the database data.
            Postgres.connect info must match the database.
        --port -p <int>
            The port to serve the database on.
    '''
    from libclipy.lib.postgres.cluster import Cluster
    cluster = Cluster(name)
    with cluster.run(port=port__p) as c:
        print(f"{cluster.name} on port:{c.port}")
        await asyncio.Event().wait()



@Command()
def psql(name='', *, user__u__U=None):
    ''' Get a psql shell to the database

    Parameters:
        <str> --name <str> | DB.connect['dbname']
            The volume name containing the database data.
            DB.connect info must match the database.
        --user -u -U <str> | DB.connect['user']
            Connect as this user
    '''
    from libclipy.lib.postgres.cluster import Cluster
    with Cluster(name).run() as c:
        c.cmd('psql', '-U', user__u__U or 'postgres', pty=True).call()



@Command()
def tst(name='', *, user__u__U=None):
    from libclipy.lib.postgres.cluster import Cluster
    cluster = Cluster(name)
    with cluster.run(tmpfs=True) as c:
        cluster.hosts = [f'127.0.0.1:{c.port}']
        with cluster.connect_sync() as cxn:
            print(cxn.execute('SELECT 1').fetchone())