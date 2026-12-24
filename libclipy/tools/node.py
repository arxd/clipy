from cli import Command, UsageError, Cmd, ConfigVar
import hashlib, base64, tempfile
from contextlib import contextmanager
from cli import project_root
from .sys_tool import SysTool
from .docker import Docker


class Node(SysTool):
    ''' A project based on npm/node.
    This class manages the building / execution using docker as a sandbox for added supply-chain attack security.
    '''
    version = ConfigVar('Node.version Which node version to use by default.', default='24.14.0')

    @classmethod
    def build():
        pass

    @classmethod
    def verify(self, version=None):
        self.docker = Docker()
        self.version = version or (project_root/'.node-version').read_text().strip()
        df = [
            'ARG NODE_VERSION=lts',
            'FROM node:${NODE_VERSION}-alpine',
            'WORKDIR /app',
            'RUN chown node:node /app',
            'RUN mkdir /home/node/.npm && chown node:node /home/node/.npm',
            'RUN mkdir /app/node_modules && chown node:node /app /app/node_modules',
            'RUN npx npm config set update-notifier false --global',
            'USER node',
        ]
        if self.docker.ensure_image(f'node-{self.version}', df, build_args={'NODE_VERSION':self.version}):
            self.docker.ensure_volume(f'npm-cache-{self.version}')


    def __init__(self, *, root):
        self.root = project_root/root
        self.name = str(self.root.relative_to(project_root))
        if not (self.root/'package.json').is_file(): raise UsageError(f"'{root}' is not an npm project folder")
    # Hash all the things that determine the node_modules output
        self.init_files = sorted([f for f in self.root.iterdir() if f.name.startswith('package') or f.name in ['.npmrc']])
        h = hashlib.sha256(self.version.encode('utf8'))
        for f in self.init_files: h.update(b'\x00' + f.name.encode('utf8') + b'\x00' + f.read_bytes())
        self.hash = base64.b64encode(b'\xff\xff'+h.digest()+b'\xff\xff', altchars=b'01').decode('utf8')
    # Ensure the node_modules volume exists
        self.node_modules = f"{self.name}-node-modules-{self.hash}"
        self.docker.ensure_volume(self.node_modules, init=self._build_node_modules)
    # Clean up old images
    # FIXME: add an age so branch switching doesn't thrash
        self.docker.gc_volumes(f"{self.name}-node-modules-", keep=self.node_modules)


    def __repr__(self):
        return f"Node{self.version}({self.name}) -> {self.root}"
    

    def _build_node_modules(self):
        with self.build_container() as c:
            c.cmd('npx', 'npm', 'install').say().call()


    @contextmanager
    def build_container(self):
        with self.container(host_files=False) as c:
            for f in self.init_files: c.cp(f, f':/app/{f.name}')
            c.cmd('chown', 'node:node', *[f'/app/{f.name}' for f in self.init_files], user='root').say().call()
            yield c
                    

    @contextmanager
    def container(self, *, host_files=True, name=None, ports=[]):
        args = ('-v', f'{self.node_modules}:/app/node_modules', '-v', f'npm-cache-{self.version}:/home/node/.npm')
        if host_files: args = ('-v', f'{self.root}:/app', *args)
        for p in ports:
            a,b = (*p.split(':'), '')[:2]
            args = ('-p', f'127.0.0.1:{a}:{b or a}', *args)
        if name: args = ('--name', name, *args)
        with self.docker.container(*args, f'node-{self.version}') as n: yield n


    def _mirror_to_host(docker, node, volume, dest):
        ''' Disposable copy of the volume's node_modules on the host, for IDE type resolution only.
            Never executed from. Re-synced only when the active volume changes.
        '''
        marker = dest/'.volume'
        if marker.exists() and marker.read_text() == volume: return
        dest.mkdir(parents=True, exist_ok=True)
        # Empty the directory but keep the directory itself (it may be a live bind-mount point)
        for child in dest.iterdir():
            if child.is_dir() and not child.is_symlink():
                import shutil; shutil.rmtree(child)
            else:
                child.unlink()
        with docker.container('-v', f'{volume}:/nm:ro', node) as c:
            c.cp(':/nm/.', dest)
        marker.write_text(volume)



@Command()
def npm(root, *args):
    ''' Wrapper for npm related commands.

    Parameters:
        <root>
            The sub-folder containing a package.json file.
        *args
            The remaining arguments are passed to npm

    Examples:
        $ ./cli.py npm city_front check -u
        $ ./cli.py npm city_front audit
    '''
    node = Node(root=root)
    with node.build_container() as c:
        args = ('npm-check', *args[1:]) if args[0] == 'check' else ('npm', *args)
        c.cmd('npx', *args, pty=True).say().call()
        for f in ['package.json', 'package-lock.json']: c.cp(f':/app/{f}', node.root/f)



def setup_debian_nodejs(*, version):
    from libclipy.lib.setup_system import write_file
    Cmd('apt-get', 'install', '-y', 'apt-transport-https', 'ca-certificates').env(DEBIAN_FRONTEND='noninteractive').sudo().say().call()
# Install gpg key
    with tempfile.NamedTemporaryFile(suffix='.gpg.key') as tmp:
        tmp.close()
        Cmd('curl', '-fsSL', 'https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key', '-o', tmp.name).say().call()
        Cmd('gpg', '--dearmor', '--yes', '-o', '/usr/share/keyrings/nodesource.gpg', tmp.name).sudo().say().call()
# Install the .sources
    arch = Cmd('dpkg','--print-architecture').call('utf8').strip()
    assert(arch in ('amd64', 'arm64')), f'Bad arch: {arch}'
    write_file('/etc/apt/sources.list.d/nodesource.sources',
        'Types: deb',
        f'URIs: https://deb.nodesource.com/node_{version}',
        'Suites: nodistro',
        'Components: main',
        f'Architectures: {arch}',
        'Signed-By: /usr/share/keyrings/nodesource.gpg'
    )
# N|solid and Nodejs Config
    write_file('/etc/apt/preferences.d/nsolid', 'Package: nsolid', 'Pin: origin deb.nodesource.com', 'Pin-Priority: 600')
    write_file('/etc/apt/preferences.d/nodejs', 'Package: nodejs', 'Pin: origin deb.nodesource.com', 'Pin-Priority: 600')
    Cmd('apt-get', 'update').env(DEBIAN_FRONTEND='noninteractive').say().call()
    Cmd('apt-get', 'install', '-y', 'nodejs').say().call()
