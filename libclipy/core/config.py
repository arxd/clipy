import contextvars, os, sys, inspect, importlib, traceback, pickle, json
from pathlib import Path

UNSET = type('UNSET', tuple(),{'__repr__':lambda _: '-', '__bool__':lambda _: False, '__reduce__':lambda _:'UNSET'})()


def config_for_target(target, *var_paths):
    ''' Call ``./cli.py -t target config *var_paths`` and return the dictionary of config values for that target
    '''
    from cli import Cmd, project_root
    all = Cmd(sys.executable, project_root/'cli.py', '-t', target, '-f', 'bin', 'config', *var_paths).call('pickle')[0]
    if not var_paths: return all
    all = tuple(all[k] for k in var_paths)
    return all[0] if len(all) == 1 else all



def bootstrap():
    ''' Shared start-up for processes launched by ``Cmd.entry_point()``.

    Reads the pickled ``(config_data, cmd_info)`` from the shared memory given by ``sys.argv[1:3]``,
    runs the config targets to set up the config vars, and sets up logging.  Returns ``cmd_info``.

    Configuration in three steps:
        1) parent/env changes things
        2) targets change defaults
        3) final changes things
    '''
    import logging, mmap
# Set logging class early so top-level getLogger() calls during imports use our logger
    from libclipy.core.logger import ClipyLogger, ClipyLogFilter
    logging.setLoggerClass(ClipyLogger)
# Read our input from shared memory
    mm_size, mm_fd = map(int, sys.argv[1:3])
    mm = mmap.mmap(mm_fd, mm_size)
    config_data, cmd_info = pickle.loads(mm[:mm_size])
    mm.close()
    os.close(mm_fd)
# 1)
    import config # Make sure the targets are registered
    for k,v in config_data.items(): ConfigVar.set_by_name(k,v)
# 2)
    ConfigVar.lock = True
    ConfigVar.preserve = False
    for t in target.v: Target.call(t)
# 3)
    ConfigVar.lock = False
    Target.call('final')
    ConfigVar.preserve = True
# With the configured verbosity we can now finish setting up logging
    logging.getLogger().setLevel((11 if verbosity.v > 0 else 20)-verbosity.v)
    ClipyLogFilter.filter_logs().stderr('{lvl} {message}{names} {rloc} {obj}')
    return cmd_info



def set_env_vars(prefix):
    import config
    # Set environment variables
    for k, value in os.environ.items():
        if not k.startswith(prefix): continue
        k = k[len(prefix):].lower()
        try:
            cfg_var = getattr(config, k)
            if isinstance(cfg_var, ConfigVar): cfg_var.v = value
        except AttributeError: pass



class Target():
    ''' A target is just a function that sets ConfigVars to set the execution environment for a particular workflow
    '''
    all = {}

    def __init__(self, system=''):
        self.system_fn = [s.strip() for s in (system if isinstance(system, (tuple,list)) else system.split(',')) if s.strip()] or ['']


    @classmethod
    def try_import(self, module_fn):
        ''' Import the `path.to.module::function` path and try to execute the target function in it, ignoring any import failure.
        '''
        module, fn = module_fn.split('::',1)
        try:
            mod = importlib.import_module(module)
        except ModuleNotFoundError:
            return
        getattr(mod, fn)()


    @classmethod
    def call(self, name, system=None):
        if name not in Target.all: return
        if system is None:
            system = globals()['system'].v
        Target.all[name].apply(system)

    def apply(self, system=''):
        for s, fn in self.system_fn:
            if not s or system == s: return fn()

    def __call__(self, fn):
        ''' The object itself is a decorator that wraps the target function
        '''
        self.name = fn.__name__
        self.system_fn = [(s,fn) for s in self.system_fn]
        if self.name in Target.all:
            Target.all[self.name].system_fn += self.system_fn
            return Target.all[self.name]
        Target.all[self.name] = self
        return self



class ConfigVar():
    ''' A simple wrapper around a ``contextvars.ContextVar``.

    It stores meta data like documentation and source file location for printing documentation about config variables.
    '''
    _cast_fns = {
        'json':lambda x: json.loads(x) if isinstance(x,str) else x,
        'split':lambda x: x.split() if isinstance(x,str) else list(x),
    }

    preserved = set()
    preserve = True # Changes made while this is True will be added to the preserved set and sent to sub-commands
    lock = False # When this is true changes only change the default value.  This is used when running config.py targets (excluding final) so that env-vars and parent-command preserved values take precedence.

    @classmethod
    def set_by_name(self, src_path, value):
        self.get_by_name(src_path).v = value


    @classmethod
    def get_by_name(self, src_path):
        ''' full.module.path::Full.name '''
        if '::' in src_path:
            module, names = src_path.split('::')
            obj = importlib.import_module(module)
            for name in names.split('.'): obj = getattr(obj, name)
        else:
            import config
            obj = getattr(config, src_path)
        if not isinstance(obj, ConfigVar): raise AttributeError(f"Invalid ConfigVar path: {src_path}")
        return obj


    def __init__(self, name='', *, loc=1, cast=None, default=UNSET, export=None):
        frame = sys._getframe(loc)
        self.loc = (frame.f_code.co_filename, frame.f_lineno)
        self.module = frame.f_globals.get('__name__')
        name_doc = name.split(' ',1)
        self.name = name_doc[0]
        self.doc = name_doc[1] if len(name_doc) == 2 else ''
        self.cast = ConfigVar._cast_fns[cast] if isinstance(cast, str) else (cast or (lambda x: x))
        self._export = export
        # python3.13 broke Path pickle across python versions
        if self._export is None: self._export = str if isinstance(cast, type) and issubclass(cast, Path) else lambda x: x
        self._default = UNSET
        if default is not UNSET: self.default = default
        if self.name: self.cvar = contextvars.ContextVar(self.name)


    @property
    def src_path(self):
        return f'{self.module}::{self.name}'


    def __hash__(self):
        return hash(self.src_path)

    def __eq__(self, other):
        return self.src_path == other.src_path

    def __str__(self):
        return self.src_path
    

    def __repr__(self):
        name_doc = f"{self.name} {self.doc}"
        return f"ConfigVar({name_doc!r}, {self.default!r}, loc={self.loc!r})"


    def __call__(self, fn):
        ''' The object itself is a decorator that uses the decorated function as its cast function

        .. code-block:: python

            @ConfigVar()
            def my_var(v=default_value):
                """ A description of my_var
                """
                return int(v)

            type(my_var) == ConfigVar
        '''
        self.cast = fn
        if fn.__doc__: self.doc = fn.__doc__
        # Figure out default value if it is not given to __init__
        sig = inspect.signature(fn)
        default = next(iter(sig.parameters.items()))[1].default
        default_value = UNSET if default is sig.empty else default
        new_default = default is not sig.empty and default_value != self.default
        if not self.name or new_default:
            if not self.name: self.name = fn.__name__
            if new_default: self.default = default_value
            self.cvar = contextvars.ContextVar(self.name)
        return self


    def uncomputed_v(self):
        try:
            return self.cvar.get()
        except LookupError:
            return self.default


    @property
    def v(self):
        v = self.uncomputed_v()
        return v.computed_value() if hasattr(v, 'computed_value') else v
    
    
    @v.setter
    def v(self, value):
        if ConfigVar.lock:
            self.default = value
        else:
            if ConfigVar.preserve: type(self).preserved.add(self)
            return self.cvar.set(self.cast(value))


    @property
    def default(self):
        return self._default

    @default.setter
    def default(self, value):
        self._default = self.cast(value)
        return self._default


    def for_child(self, value): # FIXME This is a kludge used only for out_fd, there must be a cleaner way
        self.v_child = value
        type(self).preserved.add(self)


    def export(self):
        v = self.v_child if hasattr(self, 'v_child') else self.uncomputed_v()
        try:
            return self._export(self.v_child)
        except AttributeError:
            return self._export(self.uncomputed_v())



@ConfigVar()
def target(v='local'):
    ''' The target tuple which runs the @Target functions that set variables
    '''
    return v.split('.') if isinstance(v, str) else v



class Output(ConfigVar):
    format_codes = ('str', 'pretty', 'json', 'base64', 'bin')

    def cast(self, v):
        if not isinstance(v, int) and v not in Output.format_codes:
            from .errors import UsageError
            from .pretty import CLR
            raise UsageError(f"Invalid output format code: {CLR.r}{v}{CLR.x}\nMust be one of: {CLR.y}{' '.join(Output.format_codes)}{CLR.x}")
        return v


    def __call__(self, value):
        code = self.v
        if isinstance(code, int):
            with open(code, 'wb', closefd=False) as f:
                self.send_bin(value, f)
        elif isinstance(value, BaseException):
            self.exception(value)
        else:
            getattr(self, f'send_{code}')(value)


    def close(self):
        if isinstance(fd:=self.v, int): os.close(fd)


    def exception(self, value):
        if self.v == 'pretty': return self.send_pretty(value)
        if isinstance(value, KeyboardInterrupt):
            sys.stderr.write('ctrl-c\n')
        elif hasattr(value, 'traceback_text'):
            sys.stderr.write('\n'.join(value.traceback_text))
        else:
            import traceback
            sys.stderr.write('\n'.join(traceback.format_exception(type(value), value, value.__traceback__)))


    def send_str(self, value):
        sys.stdout.write(str(value) + '\n')


    def send_pretty(self, value):
        from .pretty import print
        if value is not None: print.pretty(value)


    def send_json(self, value):
        import json
        return self.send_str(json.dumps(value))


    def send_base64(self, value):
        import base64
        return self.send_str(base64.b64encode(self._pickle(value)).decode('ascii'))

        
    def send_bin(self, value, stream=None):
        from .command.channels import PICKLE_HDR
        if stream is None: stream = sys.stdout.buffer
        data = self._pickle(value)
        try:
            stream.write(PICKLE_HDR.pack(len(data)))
            stream.write(data)
            # `out` is a 128KB BufferedWriter, so without this nothing reaches our parent until we exit,
            # which would defeat the point of Command.each_async() yielding values as they arrive.
            stream.flush()
        except BrokenPipeError:
            pass

    
    def _pickle(self, value):
        if hasattr(value, '__traceback__'):
            if not hasattr(value, 'traceback_text'):
                value.traceback_text = traceback.format_exception(type(value), value, value.__traceback__)
            value.__traceback__ = None
            value.__context__ = None
            value.__cause__ = None
        return pickle.dumps(value, protocol=5)

output = Output("output How should we format the command's output?", default='pretty')
verbosity = ConfigVar("verbosity Bump the verbosity positive or negative", default=0, cast=int)
system = ConfigVar('system The system environment where we are running cli.py', default='dev')

class LocalRoot(ConfigVar):
    def path(self, sub_path='', ensure=False):
        from cli import project_root
        p = project_root / self.v / sub_path
        if ensure: p.parent.mkdir(parents=True, exist_ok=True)
        return p


local_root = LocalRoot("local_root A path to a project-specific temporary work directory.  A relative path will be resolved relative to project_root", default='local', cast=Path)
