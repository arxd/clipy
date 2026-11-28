import os, sys, json, inspect


class _SetupPlugin():
    ''' Calls the `@setup` functions around the test session
    '''
    def __init__(self):
        self.gens = []

    def pytest_collection_finish(self, session):
        import pytest
        import libclipy.cli_testing as ct
        for fn in ct._setups:
            try:
                if inspect.isgeneratorfunction(fn):
                    gen = fn()
                    next(gen)
                    self.gens.append((fn, gen))
                else: fn()
            except Exception as e:
                pytest.exit(f"@setup {fn.__module__}::{fn.__qualname__} failed: {e!r}", returncode=3)

    def pytest_sessionfinish(self, session, exitstatus):
        for fn, gen in reversed(self.gens):
            try: next(gen)
            except StopIteration: pass
            except Exception as e: print(f"@setup {fn.__module__}::{fn.__qualname__} teardown failed: {e!r}", file=sys.stderr)
        self.gens = []


# We want to run the coverage and pytest in a separate process so that it has a clean environment to see all imports
# Launched by Cmd.entry_point(): argv is mm_size mm_fd project_root json([cov_kw, *pytest_args])
if __name__ == '__main__':
    import coverage, pytest, logging
    sys.path.insert(0, sys.argv[3])
    os.chdir(sys.path[0])
    cov_kw, *args = json.loads(sys.argv[4])
    # Start coverage before bootstrap() imports config.py (and with it much of libclipy) so top-level lines are counted
    cov = coverage.Coverage(**cov_kw, data_suffix=True)
    cov.start()
    from libclipy.core.config import bootstrap
    bootstrap()
    logging.getLogger().setLevel(logging.DEBUG) # pytest captures it and only shows it for failures
    code = pytest.main(args, plugins=[_SetupPlugin()])
    cov.stop()
    cov.save()
    sys.exit(code)



from cli import Command, ConfigVar, Cmd, Venv, project_root, Returncode

test_dirs = ConfigVar('test_dirs A list of directories under which you will find _test_x.py files.')

_setups = []

def setup(fn):
    ''' Decorator: register a function to run once in the pytest process, after collection and before any test.
    If `func` is a generator, the code after its `yield` runs after all the tests (even when they fail).
    Only modules that pytest collects register their setups.  These run outside pytest-timeout.
    '''
    key = (fn.__module__, fn.__qualname__)
    if key not in [(f.__module__, f.__qualname__) for f in _setups]: _setups.append(fn)
    return fn


@Venv('cli::main', req='pytest coverage pytest-asyncio pytest-timeout')
@Command()
def test(spec=None, /, *, coverage__c=False, keep_going__k=False):
    ''' Run all unit tests

    Each test module runs in the venv named by its module-level `__venv__ = Venv(...)` (default: this command's venv).
    The coverage and junit reports from every venv are combined.

    Parameters:
        <spec>
            The first parameter to pytest.
            e.g. some_dir/file.py::test_name
        --coverage -c
            Open coverage data in the browser
        --keep-going -k
            Don't stop at the first error
    '''
    from pathlib import Path
    from functools import reduce
    from libclipy.core.config import verbosity, local_root
    import coverage
    cov_dir = local_root.path('pytest', ensure=True)
    for f in [*cov_dir.glob('coverage*'), *cov_dir.glob('junit*.xml')]: f.unlink()
    dirs = [str(project_root/d) for d in test_dirs.v]
    cov_kw = dict(data_file=str(cov_dir/'coverage'), branch=True, source=dirs, omit=["_test*.py", "__init__.py"])
    args = reduce(lambda a,b:a+b, [['--ignore', str(x)] for x in project_root.iterdir() if x.is_dir() and str(x) not in dirs])
    pytest_ini = dict(
        asyncio_mode = 'strict', # auto
        timeout = 5,
        python_files='_test_*.py',
        asyncio_default_fixture_loop_scope='function',
    )
    args.append('-p no:logging')
    for k,v in pytest_ini.items(): args += ['-o', f'{k}={v}']
    if verbosity.v > 0: args.append('-'+'v'*verbosity.v)
    args.append('--capture=fd')
    args.append(f"--show-capture={'all' if verbosity.v > 0 else 'log'}")
    if not keep_going__k: args.append('--maxfail=1')
    args.append('--import-mode=importlib')
# Group the test files by venv
    if spec:
        path, sep, rest = spec.partition('::')
        path = Path(path) if Path(path).exists() else project_root/path
        spec = str(path.resolve()) + sep + rest
        files = sorted(path.rglob('_test_*.py')) if path.is_dir() else [path]
        if path.is_dir(): spec = None     # a directory may span venvs: each group gets only its own files
    else: files = sorted(f for d in dirs for f in Path(d).rglob('_test_*.py'))
    groups = {}
    for f in files:
        venv = _module_venv(f) or test.get_venv()
        groups.setdefault(venv.hash, (venv, []))[1].append(f)
# Run pytest in a separate process per venv (Because it needs it's own event loop and a clean module load)
    code, results = 0, []
    for venv, group in groups.values():
        junit = cov_dir/f'junit-{venv.hash}.xml'
        targets = [spec] if spec else [str(f) for f in group]
        print(f"\n=== {venv}: {len(group)} module(s)", flush=True)
        cmd, each_args = Cmd.entry_point(venv.venv_path/'bin'/'python', script=project_root/'libclipy'/'cli_testing.py',
            extra_argv=[json.dumps([cov_kw] + args + ['--junitxml', str(junit)] + targets)])
        c = cmd.on(lambda _:True,',,code').call(**each_args)
        results.append((venv, junit, c))
        code = code or c
        if c and not keep_going__k: break
# Combine the reports
    cov = coverage.Coverage(**cov_kw)
    try:
        cov.combine()
        cov.save()
        cov.html_report(directory=str(cov_dir))
        cov.xml_report(outfile=str(cov_dir/'coverage.xml'))
    except coverage.exceptions.NoDataError as e: print(f"coverage: {e}")
    _junit_summary(results, cov_dir/'junit.xml')
    if code: return Returncode(code)
    if coverage__c:
        url = str(cov_dir/'index.html')
        Cmd('open', '-a', 'Google Chrome', url).call(',,raise', Returncode(0))
        Cmd('open', '-a', 'Safari', url).call(',,raise', Returncode(0))
        import webbrowser
        webbrowser.open(url, new=2)


def _module_venv(path):
    ''' Get the `__venv__ = Venv(...)` of a test module without importing it (it may need libraries from that venv) '''
    import ast
    text = path.read_text(encoding='utf8')
    if '__venv__' not in text: return None
    for node in ast.parse(text, str(path)).body:
        if not (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '__venv__' for t in node.targets)): continue
        call = node.value
        if not (isinstance(call, ast.Call) and getattr(call.func, 'id', getattr(call.func, 'attr', None)) == 'Venv'):
            raise ValueError(f"{path}:{node.lineno} __venv__ must be assigned a Venv(...) call")
        try:
            return Venv(*[ast.literal_eval(a) for a in call.args], **{k.arg: ast.literal_eval(k.value) for k in call.keywords})
        except ValueError:
            raise ValueError(f"{path}:{node.lineno} __venv__ = Venv(...) arguments must be literals")
    return None


def _junit_summary(results, out):
    import xml.etree.ElementTree as ET
    from cli import CLR
    merged = ET.Element('testsuites')
    totals = dict(tests=0, failures=0, errors=0, skipped=0)
    for venv, junit, code in results:
        if not junit.exists(): continue
        root = ET.parse(junit).getroot()
        for s in [root] if root.tag == 'testsuite' else list(root):
            merged.append(s)
            for k in totals: totals[k] += int(s.get(k, 0))
    failed = totals['failures'] + totals['errors']
    passed = totals['tests'] - failed - totals['skipped']
    results = [f"{CLR.g}{passed} passed{CLR.x}"]*bool(passed)
    results += [f"{CLR.r}{failed} failed{CLR.x}"]*bool(failed)
    results += [f"{CLR.y}{totals['skipped']} skipped{CLR.x}"]*bool(totals['skipped'])
    print('  '.join(results))
    ET.ElementTree(merged).write(out, encoding='utf-8', xml_declaration=True)
