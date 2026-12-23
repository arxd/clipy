import shutil, json, hashlib
from pathlib import Path
from config import local_root
from collections import namedtuple
from libclipy.tools.git import Git
from cli import UsageError, Venv
from libclipy.core.pretty import CLR

DFile = namedtuple('DFile', ('path', 'status', 'ref_hash', 'proj_hash', 'proj_hash_cached'))

class Project():

    def __init__(self, path=None, sync_hashes=None):
        self.git = Git(repo=path and Path(path).expanduser())
        self.sync_hashes = sync_hashes or {}

    def __str__(self):
        return str(self.git.repo)
    
    def __eq__(self, other):
        return str(self) == str(other)

    @property
    def info_path(self):
        return self.file('libclipy/core/info.json')

    @classmethod
    def all(self):
        yield from Projects().all.values()

    @classmethod
    def lookup(self, name):
        return Projects()[name]

    @property
    def info(self):
        ''' Read the info metadata from the top comment of cli.py
        '''
        if not hasattr(self, '_info'):
            self._info = json.loads(self.info_path.read_text(encoding='utf8'))
        return self._info
    

    def set_info(self, **kwargs):
        self.info.update(kwargs)
        self.info_path.write_text(json.dumps(self._info, ensure_ascii=False, indent=2), encoding='utf8')

    
    def copy_to(self, path, proj, *, overwrite=True):
        ''' Copy a file `path` from this (clipy) project to `proj`.
        '''
        dest = proj.file(path)
        if dest.exists() and not overwrite: return
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.file(path), dest)


    def _feature_files(self, feature, all_features):
        ''' Yields files (relative paths) needed for the given feature.
        This only works when Project() is the clipy repository.
        '''
        clipy = Project()
        if feature == 'core':
            yield from ['cli.py', 'libclipy/__init__.py', ]
            yield from [f"libclipy/tools/{f}" for f in ['__init__.py', 'sys_tool.py', 'git.py', 'uv.py']]
            def _exclude(f):
                if f.name.startswith('_test'): return True
                if f.name == 'info.json': return True
            yield from [f for f in clipy.git.ls('libclipy/core') if not _exclude(f)]
        elif feature == 'web':
            yield from [f for f in clipy.git.ls('web')]
            yield from [f for f in clipy.git.ls('libclipy/web')]
        elif feature == 'dep':
            def _exclude(f):
                if f.name.startswith('_test'): return True
                if f.name == 'cc.py' and 'cc' not in all_features: return True
            yield from [f for f in clipy.git.ls('libclipy/core/dep') if not _exclude(f)]
        elif feature == 'docs':
            yield from [f"docs/{f}" for f in ['_static/.gitkeep','_static/favicon.png','issues.rst.tmpl','conf.py','ext/markdown_mermaid.py']]
            yield f'libclipy/cli_docs.py'
        elif feature.startswith('cli.'):
            yield f'libclipy/cli_{feature[4:]}.py'
        elif feature.startswith('lib.'):
            if clipy.file(f'libclipy/lib/{feature[4:]}').is_dir():
                yield from [f for f in clipy.git.ls(f'libclipy/lib/{feature[4:]}') if not f.name.startswith('_test')]
            else:
                yield f'libclipy/lib/{feature[4:]}.py'
        elif not clipy.file(f'libclipy/tools/{feature}.py').exists():
            raise ValueError(f"Unknown Feature: {feature}")
        else:
            yield f'libclipy/tools/{feature}.py'
            

    def files(self, *features):
        ''' Returns a list of file Paths matching the features this project subscribes to
        '''
        files = set()
        all_features = ['core', *(features or self.info['features'])]
        for feature in all_features:
            files.update(set(self._feature_files(feature, all_features)))
        return set([Path(f) for f in files])


    def file(self, f):
        p = self.git.repo / f
        return p.with_suffix('') if not p.exists() and p.suffix == '.tmpl' else p


    def diff(self):
        ''' Figure out what files differ between this project and the clipy reference.
        '''
        clipy = Project()
        files = set(map(str, clipy.files(*self.info['features'])))
        dfs = {}
    # Deprecated files
        for f in set(self.info['hashes'].keys()) - files:
            dfs[f] = DFile(f, 'd', None, None, None)
    # Expected files
        for f in files:
            hs = clipy.hash(f), self.hash(f)
            proj_hash_cached = self.sync_hashes.get(f)
            status = 'r'*(hs[0] != self.info['hashes'].get(f))
            status += 'p'*(hs[1] != proj_hash_cached)
            dfs[f] = DFile(f, status, *hs, proj_hash_cached)
        return dfs


    def hash(self, path):
        try:
            with open(self.file(path), 'rb') as f:
                return hashlib.sha256(f.read()).hexdigest()
        except:
            return ''


    def description(self):
        desc = []
        with open(self.file('README.rst'), 'r', encoding='utf8') as f:
            while (line:=f.readline()).strip(): pass
            while (line:=f.readline()).strip(): desc.append(line)
        return ''.join(desc)


    def set_sync_hashes(self, hashes):
        self.sync_hashes = hashes
        p = Projects()
        p[str(self)].sync_hashes = hashes
        p.save()


    def verify_features(self, features):
        for f in features:
            if f not in self.info['features']:
                raise UsageError(f"Invalid feature: {CLR.r}{f}{CLR.x}\nMust be one of: {CLR.m}{' '.join(self.info['features'])}{CLR.x}")



class Projects():
    ''' A cached list of known clipy projects
    '''
    @property
    def all(self):
        if not hasattr(self, '_all'):
            try:
                data = json.loads(local_root.path('projects.json').read_text(encoding='utf8'))
                self._all = {p:Project(p, sync_hashes=s) for p,s in data.items()}
            except Exception:
                self._all = {}
        return self._all


    def __getitem__(self, name):
    # If it is a pathname make it a full path.
        if isinstance(name, Path) or Path(name).exists():
            name = str(Path(name).expanduser().resolve())
    # Is name just the project name?
        match = [p for p in self.all if p.endswith('/'*(name[0]!='/') + name)]
        if len(match) == 1: return self.all[match[0]]
        if len(match) > 1: raise ValueError(f"Multiple projects matching {name!r}: {[str(m) for m in match]}")
    # A new project
        if name[0] != '/': raise ValueError(f"Project not found: {name!r}")
        p = Project(name)
        if not p.info.get('version'): raise ValueError(f"Not a clipy project: {p}")
        self._all[str(p)] = p
        self.save()
        return p


    def save(self):
        txt = json.dumps({str(p):p.sync_hashes for p in self._all.values()}, ensure_ascii=False, indent=2)
        local_root.path('projects.json', ensure=True).write_text(txt, encoding='utf8')
    