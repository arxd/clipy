'''
sequenceDiagram
    participant Admin
    participant A as DB A (old primary)
    participant B as DB B (standby)
    participant C as DB C (standby)
    participant App as Applications

    Note over A,C: Normal operation: A is primary, B and C are replicas

    Admin->>App: Switch write pools to B
    Note over App,B: Writes fail while B is still a standby
    Note over App: Retry failed / uncertain operations using the same operation_id

    Admin->>A: ALTER DATABASE app ALLOW_CONNECTIONS false
    Admin->>A: Terminate existing application connections
    A->>A: Abort remaining active transactions

    Note over A,B: A is now fenced and B has applied all acknowledged synchronous commits

    Admin->>B: Promote to primary
    B->>B: Accept writes

    Note over App,B: Retry operations against B
    App->>B: Submit operation_id + request
    B->>B: Check completed_operations
    alt Operation already committed
        B-->>App: Return previously stored result
    else Operation not committed
        B->>B: Execute transaction and record result atomically
        B-->>App: Return result after commit
    end

    Admin->>A: Reconfigure as standby of B
    Admin->>C: Reconfigure as standby of B
    Admin->>B: Configure synchronous replication
    Note over A,C: Replication topology restored
'''
from cli import ConfigVar

pg_version = ConfigVar("pg_version Postgres version when creating new database servers", default=18)
db_hosts = ConfigVar("db_hosts A list of hosts where inital cluster topology information can be located.", cast='split', default='127.0.0.1:5432')
pg_password = ConfigVar("pg_password Password for the postgres user", default='postgres')

