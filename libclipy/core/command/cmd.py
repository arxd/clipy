import os, sys, subprocess, signal
from pathlib import Path
from .channels import ReadLines, Write, ReadBin, Read, Channel, ReadPickle, Mem, _NULL
from ..errors import CmdError

class Exec():
    ''' When this is returned as an output of a Command it triggers an os.exec()
    '''
    def __init__(self, **kwargs):
        kwargs.setdefault('data', None)
        for k,v in kwargs.items(): setattr(self, k, v)

    def __call__(self):
        sys.stdout.flush()
        sys.stderr.flush()
        if self.env is None: (os.execv if self.cmd.startswith(os.path.sep) else os.execvp)(self.cmd, self.args)
        (os.execve if self.cmd.startswith(os.path.sep) else os.execvpe)(self.cmd, self.args, self.env)            



class _Conditions():
    ''' handle accumulation of conditions for a call() or call_async()
    '''
    FMTS = ('', 'pass', 'null', 'utf8', 'bin', 'json', 'lines', 'pickle')
    ACTIONS = ('', 'raise', 'code', 'value')

    @staticmethod
    def make_output(channels):
        _get = lambda src: channels[src].data if isinstance(channels[src], Read) else None
        return dict(stdout=_get('stdout'), stderr=_get('stderr'))


    def __init__(self):
        self.channels = {'stdout':'', 'stderr':''}
        self.conditions = []


    def parse(self, condition, fmt, value):
    # Verification
        code = (*fmt.split(','), '', '')[:3]
        def _assert(msg, x, xs):
            if x not in xs: raise ValueError(f"Illegal {msg} {x!r}, must be one of: {' '.join(map(repr, xs))}")
        _assert('stdout', code[0], _Conditions.FMTS)
        _assert('stderr', code[1], _Conditions.FMTS)
        _assert('action', code[2], _Conditions.ACTIONS)
    # Do we need to capture stdout/stderr?
        def _channels(key, fmt):
            if fmt not in ('','pass','null'): fmt = 'buf'
            self.channels[key] = fmt if not (k:=self.channels[key]) else k if not fmt else k if k==fmt else 'buf'
        _channels('stdout', code[0])
        _channels('stderr', code[1])
        self.conditions.append((condition, code, value))


    def return_value(self, cmd, returncode, output):
        keep = []
    # Turn the data collected by 'buf' and format it how the user requested
        def _fmt(src, fmt):
            if output[src] is None: return
            if fmt in ('','pass'): getattr(sys, src).buffer.write(output[src])
            elif fmt == 'null': pass
            elif fmt == 'bin': keep.append(output[src])
            elif fmt == 'utf8': keep.append(output[src].decode('utf8'))
            elif fmt == 'json':
                import json
                keep.append(json.loads(output[src].decode('utf8')))
            else:
                parser = {'lines':ReadLines, 'pickle':ReadPickle}[fmt](buffer=output[src], done=True, b1=len(output[src]))
                vs = []
                while (v:=parser.parse()) != _NULL: vs.append(v)
                keep.append(vs)
                
    # Execute the action
        def _do(stdout, stderr, action, value):
            _fmt('stdout', stdout)
            _fmt('stderr', stderr)
            if action == 'code': keep.append(returncode)
            elif action == 'value': keep.append(value)
            v = None if not keep else keep[0] if len(keep) == 1 else keep
            if action == 'raise':
                if isinstance(value, Exception): raise value
                kwargs = {'keep':v, 'cmd':cmd, 'returncode':returncode, **output}
                if isinstance(value, type) and issubclass(value, Exception): raise value(**kwargs)
                if value is not None: kwargs['msg'] = str(value)
                raise CmdError(**kwargs)
            return v
    
    # Find the first matching condition
        for condition, code, value in self.conditions:
            if condition is True: return _do(*code, value)
            elif isinstance(condition, int) and condition is not False:
                if condition == returncode: return _do(*code, value)
            elif isinstance(condition, (set, list, tuple)):
                if returncode in condition: return _do(*code, value) 
            elif condition(returncode): return _do(*code, value)
            else: raise ValueError(f"Invalid condition: {condition}")



class Cmd():
    '''
    FIXME: write this docstring
    FIXME: say should record the message so that it can be attached to a CmdError
    '''

    @staticmethod
    async def all(*cmds):
        import asyncio
        group = asyncio.gather(*cmds)
        try:
            return await group
        finally:
            group.cancel()
            await group


    def __init__(self, *args):
        if isinstance(args[0], (list, tuple)): args = (*args[0], *args[1:])
        elif not isinstance(args[0], (str, Path)): raise NotImplementedError() # FIXME: Pass a Command
        self.args = list(map(str, args))
        if not isinstance(self.args, list): raise ValueError(f"Only a list of args is currently supported")
        self._env = {}
        self._conditions = None
        self._sudo = None


    def __repr__(self):
        return f"Cmd({', '.join(map(repr, self.args))})"


    def __call__(self, *args):
        ''' Clone this Cmd and add additional arguments.
        '''
        cmd = Cmd(*self.args, *args)
        cmd._env = self._env.copy()
        return cmd


    def sudo(self, user_group=''):
        self._sudo = (*user_group.split(':'), '')[:2]
        self.args[0:0] = ['sudo', '-E'] + ['-u', self._sudo[0]]*bool(self._sudo[0]) + ['-g', self._sudo[1]]*bool(self._sudo[1])
        return self
    

    def say(self, msg=''):
        if msg: print(msg)
        print(f"  $ {self.shell_cmd}")
        return self


    @property
    def shell_cmd(self):
        import shlex
        cmd = [self.args[0], shlex.join(self.args[1:])]
        if self._env:
            vars = ' '.join(f'{k}={shlex.quote(v)}' for k,v in self._env.items() if k!='!')
            cmd.insert(0, f"env -i {vars}" if '!' in self._env else f"{vars}")
        return ' '.join(cmd)
        

    def env(self, **kwargs):
        for k,v in kwargs.items(): self._env[k] = str(v)
        return self


    def env_set(self, **kwargs):
        self._env['!'] = True
        return self.env(**kwargs)


    def env_clear(self, **kwargs):
        self._env = {}
        return self.env(**kwargs)


    @property
    def environ(self):
        if '!' in self._env:
            e = self._env.copy()
            del e['!']
        elif self._env:
            e = os.environ.copy()
            e.update(self._env)
        else: return None
        return e


    def exec(self, **data):
        return Exec(cmd=self.args[0], args=self.args, env=self.environ)


    def _channels(self, stdout=None, stderr=None, stdin=None, **channels):
        ''' Use shortcut string codes to create Channels for stdin/stdout/stderr.

        You can pass a Channel or one of the following simple values for stdout/stderr:

            * ``None`` | '' | 'pass' -> None : Output is not captured
            * 'null' -> subprocess.DEVNULL : Capture and drop output.
            * 'lines' -> subprocess.PIPE : Capture output and yield utf8 encoded lines (with included trailing newline)
            * 'bin' -> subprocess.PIPE : Capture output and yield chunks of binary data
            * 'buf' -> subprocess.PIPE : Capture output into buffer but don't yield anything
            * 'pickle' -> pipe : Capture output and yield a sequence of unpickled objects

        For stderr you can additionally use:

            * 'stdout' -> subprocess.STDOUT : Redirect stderr to stdout

        For stdin you have these options:

            * None -> No stdin pipe
            * str | bytes -> Data is sent on the pipe and then the pipe is closed
            * True -> The pipe is only created.  You can send at your leasure.  Then close the pipe by manually sending ``None``.

        '''
        def _build(src, kind):
            if isinstance(kind, Channel): return kind
            if src == 'stdin' and kind is not None and kind is not False:
                chan = Write(src=src)
                chan.child_fd, chan.fd = os.pipe()
                if kind is not True:
                    chan.send(kind)
                    chan.send(None)
            else:
                kinds = {None:None, 'pass':None, '':None, 'stdout':subprocess.STDOUT, 'null':subprocess.DEVNULL}
                chan = Channel(src=src, child_fd=kinds.get(kind, subprocess.PIPE)) # Yes, child_fd has the overloaded job of carrying the popen arg value.  subprocess.PIPE will get replaced with a manually created pipe (below)
            if src != 'stdin' and chan.child_fd is subprocess.PIPE:
                p = os.pipe()
                chan = {'lines':ReadLines, 'bin':ReadBin, 'pickle':ReadPickle, 'buf':Read}[kind](src=src, fd=p[0], child_fd=p[1])
            return chan
        return {
            'stdout': _build('stdout', stdout),
            'stderr': _build('stderr', stderr),
            'stdin': _build('stdin', stdin),
            **channels
        }


    def _get_conditions(self, fmt, value):
        if not (c:=self._conditions):
            c = _Conditions()
            c.parse(0, fmt or '', value)
            fmt = None
        c.parse(lambda _:True, ',,raise' if fmt is None else fmt, 'Non-zero returncode' if fmt is None else value)
        # Reset conditions so that the Cmd object can be used for another call
        self._conditions = None
        return c
    

    def on(self, condition, fmt='', value=None):
        ''' If the given condition matches the command's return value then the `fmt` rule will be applied.  See: call()
        The condition may be one of the following:

        * int : Equals the returncode
        * list, tuple, set : Contains the returncode
        * callable : A callable taking the returncode as a parameter and returning a truthy value
        '''
        if self._conditions is None: self._conditions = _Conditions()
        self._conditions.parse(condition, fmt, value)
        return self
    

    def call(self, fmt=None, value=None, *, stdin=None, **kwargs):
        ''' This executes the command and supplies the default case if none of the previously configured (via on()) cases match.

        If there has not been any call to `on()` then `fmt` and `value` are for a successful zero return code, and anything else is ',,raise'.
        If there have been `on()` calls, then `fmt` and `value` are used when when none of the `on()` clauses matches (the default `fmt` being ',,raise')
        
        Parameters:
            fmt :str = "stdout,stdin,action"
                Where stdout/stdin tells you what to do with those streams:

                * ''   : We don't care what happens (defer to a different on())
                * pass : Send the stream to stdout (or stderr)
                * null : Supress it with ``subprocess.DEVNULL``
                * json : Keep it and parse it as json
                * bin  : Keep it as binary
                * utf8 : Keep it as utf8 text

                The action tells you what to return in addition to what you kept from stdin/stdout.

                * ''      : Return only what was kept from stdout, stderr
                * 'raise' : Raise a `CmdError` containing what you kept, the returncode, and the `value` you supplied as the msg.
                * 'code'  : Return the returncode
                * 'value' : Return the `value` you supplied

                The resulting return value of the call will be a tuple of all of the values ``(stdout, stderr, action)`` that you kept.
                If there is only a single value to return then it is returned by itself without the tuple.
                If there are no values to return then ``None`` is returned.

            value
                If `fmt`'s action is 'value' then this value is returned.
                If the action is 'raise' then this value is the text of the `CmdError` object.

            stdin
                What data do you want to send to stdin?  It can be a string, bytes, or ``None``.

        '''
        c = self._get_conditions(fmt, value)
        with self.iter_sync(stdin=stdin, **c.channels, **kwargs) as iter:
            iter.wait()
        return c.return_value(self, iter.returncode, _Conditions.make_output(iter.channels))


    async def call_async(self, fmt=None, value=None, *, stdin=None, kill=signal.SIGTERM, **kwargs):
        ''' async version of `call()`
        '''
        c = self._get_conditions(fmt, value)
        async with self.iter_async(stdin=stdin, **c.channels, **kwargs) as iter:
            await iter.wait()
        return c.return_value(self, iter.returncode, _Conditions.make_output(iter.channels))


    def each(self, **kwargs):
        ''' A generator for iter_sync so that we can catch GeneratorExit
        '''
        iter = self.iter_sync(**kwargs)
        try:
            for item in iter: yield item
        except GeneratorExit:
            iter.close()


    async def each_async(self, **kwargs):
        ''' A generator for iter_async so that we can catch GeneratorExit
        '''
        iter = self.iter_async(**kwargs)
        try:
            async for item in iter: yield item
        except GeneratorExit:
            await iter.close()


    def iter_sync(self, *, kill=signal.SIGTERM, **channels):
        ''' Start the subprocess in a synchronous mode with `channels` connected.  See _channels()
        '''
        from .iter_sync import SyncIterator
        return SyncIterator(cmd=self, kill=kill, channels=self._channels(**channels))


    def iter_async(self, *, kill=signal.SIGTERM, **channels):
        ''' Start the subprocess in an asynchronous mode with `channels` connected.  See _channels()
        '''
        from .iter_async import AsyncIterator
        return AsyncIterator(cmd=self, kill=kill, channels=self._channels(**channels))


    @classmethod
    def entry_point(self, venv_path, *, pipe=False, script=None, extra_argv=(), **cmd_info):
        ''' Build a Cmd that runs `script` (default: entry_point.py) in `venv_path`.
        The script must call ``libclipy.core.config.bootstrap()`` to receive the config and `cmd_info`.
        argv is: mm_size mm_fd project_root *extra_argv
        '''
        from libclipy.core.config import ConfigVar, output
        from .channels import ReadPickle
        from cli import project_root
        if pipe:
            p = os.pipe()
            cmd = ReadPickle(src='cmd', fd=p[0], child_fd=p[1])
            output.for_child(cmd.child_fd)
        mm = Mem(src='mm', data=({var.src_path:var.export() for var in ConfigVar.preserved}, cmd_info))
        each_args = dict(mm=mm) if not pipe else dict(cmd=cmd, mm=mm)
        script = script or project_root/'libclipy'/'core'/'entry_point.py'
        return Cmd(venv_path, '-I', script, mm.size, mm.child_fd, project_root, *extra_argv), each_args
