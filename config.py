from cli import Target, ConfigVar
from libclipy.cli_grep import grep_groups
from libclipy.cli_util import codes
from libclipy.core.config import verbosity, local_root, output, system, target
from libclipy.cli_testing import test_dirs
from libclipy.tools.uv import Uv
from libclipy.tools.gpg import Gpg
from libclipy.cli_gcp import setup_enabled
from libclipy.lib.setup_system import SetupSystem
from server import ws_url, caps_defs
uv_cmd = Uv.cmd
gpg_home = Gpg.home

hostname = ConfigVar('hostname This is used to create a certificate', default='localhost')

@Target()
def local():
    grep_groups.v = {'tests':r'.*/_test.*', 'docs':r'docs/.*', 'core':r'libclipy/core/.*', 'lib':r'libclipy/lib/.*', 'web':r'(libclipy/)?web/.*', 'tools':r'libclipy/tools/.*', 'libclipy':r'libclipy/.*'}
    test_dirs.v = ['libclipy', 'server']
    codes.v = {
        '': ('', ['local', 'config.py']),
        'd': ('documentation', ['docs', 'README.rst']),
        'c': ('libclipy', ['libclipy', 'cli.py']),
        'w': ('web', ['web']),
    }
    ws_url.v = 'wss://localhost/ws'
    caps_defs.v = {'ping':'', 'root':'ping'}
    Target.try_import('local.config::local')


@Target()
def stage():
    setup_enabled.v = True
    Target.try_import('local.config::stage')
