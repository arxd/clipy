import re
from cli import ConfigVar

protocol = ConfigVar('protocol The first of the websocket protocols', default='v0')
max_msg_size = ConfigVar('max_msg_size The maximum allowed websocket message size', default=4*1024*1024)
server_blobs = ConfigVar('server_blobs The base directory (resolved relative to local_root) for server blob files', default='server_blobs')
client_blobs = ConfigVar('client_blobs The base directory (resolved relative to local_root) for client blob files', default='client_blobs')
ws_url = ConfigVar('ws_url The websocket using ws:// or wss://', default='')
client_salt = ConfigVar("client_salt Clients send sha256(plain_text+pw_salt)", default='salty')
stale_client_retention_days = ConfigVar("stale_client_retention_days How many days do we keep stale ClientID records before purging", default=30)
root_pw = ConfigVar("root_pw The root account password", default='root')

class CapsDefs(ConfigVar):
    name_re = re.compile(r'[a-zA-Z_]\w{0,31}')

@CapsDefs()
def caps_defs(v):
    ''' Define roles and permission capabilities.
    
    A permission has a value of "", and a role is a space-separated string containing one or more roles/permissions.
    Names must not be longer than 32 characters and be valid identifiers.
    Permissions starting with an underscore will be sent to clients.
    Permissions and roles listed in __deprecated__ may not be set on the database.

    Example:
        {'pA':'', 'pB':'', '_pC':'', 'rA':'_pC rB', 'rB':'pA pB', '__deprecated__':'pA _pC'}
    '''
    if isinstance(v, str):
        import json
        v = json.loads(v)
    def _validate_roles(name, roles, names):
        if name in names: raise ValueError(f"Recursive roles definition: {name!r}")
        for r in roles.split():
            if r not in v: raise ValueError(f"No cap named: {r!r}")
            _validate_roles(r, v[r], names+[name])
    for name, roles in v.items():
        if not CapsDefs.name_re.fullmatch(name): raise ValueError(f"Invalid cap name: {name}")
        _validate_roles(name, roles, [])
    return v


class BlobError(Exception): pass
class ConnectionClosed(Exception): pass
class Unauthorized(Exception): pass
class OutOfDate(Exception): pass
