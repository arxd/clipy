import sys, hashlib
from .config import ConfigVar
from pathlib import Path
from functools import cached_property
import json


class Venv():
    ''' This represents a desired virtual environment for a command.
    '''
    root = ConfigVar('Venv.root The path where the python virtual environments will be kept.  A relative path will be relative to local_root.', default='.python', cast=Path)

    @classmethod
    def all(self, *patterns, system=None):
        # FIXME: Make sure this returns all venvs regardless of system. That means all files containing Venv dfns must be importable on any system
        from cli import main
        venvs = {}
        for name, cmd in main.sub_command_tree(*patterns):
            for venv in cmd.venv or main.venv:
                venvs.setdefault(venv.hash, (venv,[]))
                venvs[venv.hash][1].append((name,cmd))
        return dict(venvs.values())


    def __init__(self, parent=None, **kwargs):#, python=None, req=None, system_packages=None, system=None):
        ''' Define a virtual environment.

        All parameters can be strings using space-separation, or lists.

        Parameters:
            python | default None
                The required python version. e.g. '3.10' or '>=3.10 <3.13'
                If `None` then the current executing python is used.

            req | default None
                Packages that need to be installed in this virtual environment.

            system_packages
                Allow system packages to be visible from the virtual environment.
            
            system
                The external system environment (or a list of environments) that this virtual environment is valid for.
        '''
        self._parent = parent
        self.kwargs = kwargs


    def __str__(self):
        return f'{self}'


    def __repr__(self):
        return f'{self:xl}'
    
        
    def __format__(self, fmt):     
        if fmt == '': return f"Venv#{self.hash[:6]} {','.join(self.python)} {self.req} {'+system'*self.system_packages}"
        args = ', '.join(f'{k}={v!r}' for k,v in (self.kwargs | {'parent':self._parent}).items())
        return f"Venv#{self.hash}({args})" + f" -> {self}"*('x' in fmt)


    def __getitem__(self, key):
        if key == 'system_packages': return self.kwargs.get('key')
        _to_list = lambda v: [x.strip() for x in v.split(' ') if x.strip()] if isinstance(v, str) else list(v)
        return (v:=self.kwargs.get(key)) and _to_list(v)


    @cached_property
    def parent(self):
        if isinstance(self._parent, Venv): return self._parent
        if hasattr(self._parent, 'get_venv'): return self._parent.get_venv(self['system'])
        if isinstance(self._parent, str):
            import importlib
            module, name = self._parent.split('::')
            return getattr(importlib.import_module(module), name).get_venv(self['system'])
        if self._parent is not None: raise ValueError(f"Invalid parent: {self._parent}")


    @cached_property
    def python(self):
        if self['python']: return sorted(self['python'])
        return self.parent.python if self.parent else []


    @cached_property
    def req(self):
        # FIXME: Merge reqs better even if there are versions attached
        return sorted(set(self['req'] or []) | set(self.parent.req if self.parent else []))


    @cached_property
    def system_packages(self):
        if self['system_packages'] is not None: return self['system_packages']
        return self.parent.system_packages if self.parent else False


    @cached_property
    def system(self):
        return sorted(self['system'] or (self.parent.system if self.parent else []))

    
    def for_system(self, system):
        return not self.system or not (set(system or []) - set(self.system))


    @cached_property
    def hash(self):
        return hashlib.sha256(f'{self.system_packages};{self.req};{self.python}'.encode()).hexdigest()[:40]


    def __call__(self, cmd):
        ''' This venv can be used as a decorator to a `Command`
        '''
        cmd.venv.insert(0, self)
        return cmd

    
    @cached_property
    def venv_path(self):
        from .config import system
        path = Venv.get_root() / self.hash
        if path.exists(): return path
        import json
        from cli import project_root
        from libclipy.tools.uv import Uv
        from libclipy.core.errors import MissingTool
        print(f"Create venv {path} system:{system.v!r} {self!r}")
        info_path = project_root/'libclipy'/'core'/'info.json'
        info = json.loads(info_path.read_text(encoding='utf8'))
        try:
            uv = Uv()
        except MissingTool as e:
            import sys
            from libclipy.core.pretty import print as p
            p.pretty(e)
            sys.exit(1)
        venvs = self.get_info_venvs()
        uv.venv('-p', ','.join(self.python), *('--system-site-packages',)*self.system_packages, path).say().call()
        if system.v in venvs.get(self.hash,[]):
            uv.pip('install', '--compile-bytecode', '--python', path, '-r', '-').say().call(stdin='\n'.join(info['venvs'][self.hash][system.v]))
        else:
            uv.pip('install', '--compile-bytecode', '--python', path, '-r', '-').say().call(stdin='\n'.join(self.req))
            out = uv.pip('freeze', '--python', path).say().call('utf8')
            venvs.setdefault(self.hash, {})
            venvs[self.hash][system.v] = [o.strip() for o in out.split('\n') if o.strip()]
            self.set_info_venvs(venvs)
        return path


    @staticmethod
    def get_root():
        from .config import local_root
        return local_root.path(Venv.root.v.expanduser())


    @classmethod
    def info_path(self):
        from cli import project_root
        return project_root/'libclipy'/'core'/'info.json'


    @classmethod
    def get_info_venvs(self):
        return json.loads(self.info_path().read_text(encoding='utf8')).get('venvs', {})


    @classmethod
    def set_info_venvs(self, venvs):
        info = json.loads(self.info_path().read_text(encoding='utf8'))
        info['venvs'] = venvs
        self.info_path().write_text(json.dumps(info, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
