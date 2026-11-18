"""Offline runtime selection; explicit one-time Tsinghua wheel provisioning.

Only standard-library imports here. The caller's Python version never implies
that Torch must be installed again. Existing working interpreters win first.
"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

INDEX = 'https://pypi.tuna.tsinghua.edu.cn/simple'
# Fresh Windows CPU-compatible wheels. Reused runtimes are NOT downgraded.
PACKAGES = ['torch==2.5.1', 'torchvision==0.20.1', 'timm==0.9.16',
            'huggingface-hub==0.28.1', 'numpy==1.26.4', 'Pillow==11.3.0',
            'opencv-python-headless==4.11.0.86', 'scipy==1.15.3', 'PyYAML>=6',
            'safetensors>=0.4', 'packaging', 'requests', 'tqdm', 'filelock',
            'fsspec', 'typing-extensions', 'certifi', 'charset-normalizer',
            'idna', 'urllib3', 'colorama', 'sympy==1.13.1', 'networkx', 'jinja2',
            'MarkupSafe', 'mpmath', 'setuptools']
HEAVY_CHECK = """
import json,sys
sys.path[:0]=json.loads(sys.argv[1])
import torch,torchvision,timm,cv2,numpy,scipy,PIL
from scipy.sparse.linalg import cg
from torchvision.ops import nms
nms(torch.tensor([[0.,0.,2.,2.]]),torch.tensor([1.]),.5)
print(json.dumps(dict(python=sys.executable,python_tag='%d.%d'%sys.version_info[:2],
 torch=torch.__version__,torchvision=torchvision.__version__,timm=timm.__version__,
 numpy=numpy.__version__,scipy=scipy.__version__)))
"""
LIGHT_CHECK = """
import json,sys
sys.path[:0]=json.loads(sys.argv[1])
import numpy,PIL
print(json.dumps(dict(python=sys.executable,python_tag='%d.%d'%sys.version_info[:2],
 numpy=numpy.__version__,Pillow=PIL.__version__)))
"""


def skill_root():
    candidates = [Path(os.environ['SBE_SKILL_ROOT'])] if os.environ.get('SBE_SKILL_ROOT') else []
    candidates.append(Path(__file__).resolve().parent.parent)
    for path in candidates:
        if (path/'vendor/MobileSAM/PROVENANCE.json').is_file():
            return path.resolve()
    raise ValueError('Bundled MobileSAM not found. Set SBE_SKILL_ROOT to the installed skill; do not git clone or download SAM.')


def clean_env():
    env = os.environ.copy()
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
    env.pop('PYTHONPATH', None); env.pop('PYTHONHOME', None)
    return env


def read_config(root):
    try:
        return json.loads((root/'.runtime/runtime.json').read_text(encoding='utf-8-sig'))
    except (ValueError, OSError):
        return {}


def records(config):
    result = [config['selected']] if config.get('selected') else []
    result.extend(config.get('runtimes', []))
    if config.get('python_tag'):
        result.append({'python': config.get('versions', {}).get('python'),
                       'python_tag': config['python_tag'], 'paths': config.get('paths', []),
                       'versions': config.get('versions', {})})
    return result


def interpreter_paths(root, config):
    # A portable interpreter owned by this copy wins over stale external paths.
    values = []
    for pattern in ('.runtime/python*/python.exe', '.runtime/python*/bin/python3'):
        values.extend(root.glob(pattern))
    values.extend(r['python'] for r in records(config) if r.get('python'))
    portable_only = os.environ.get('SBE_PORTABLE_ONLY') == '1'
    if portable_only:
        values = [p for p in values if Path(p).resolve().is_relative_to(root.resolve())]
    if os.environ.get('SBE_PYTHON') and not portable_only: values.append(os.environ['SBE_PYTHON'])
    if not portable_only: values.append(sys.executable)
    task_home = Path.home()
    for pattern in ('.cache/codex-runtimes/*/dependencies/python/python.exe',
                    '.workbuddy/binaries/python/versions/*/python.exe',
                    'AppData/Local/Programs/Python/Python*/python.exe'):
        if not portable_only: values.extend(task_home.glob(pattern))
    for name in ('python', 'python3', 'python3.12'):
        value = shutil.which(name)
        if value and not portable_only: values.append(value)
    if not portable_only and os.name == 'nt' and shutil.which('py'):
        try:
            found = subprocess.run(['py', '-0p'], capture_output=True, text=True, timeout=10, env=clean_env())
            values.extend(re.findall(r'([A-Za-z]:[^\r\n]*?python(?:\.exe)?)\s*$', found.stdout, re.M))
        except (OSError, subprocess.TimeoutExpired): pass
    seen = set()
    for value in values:
        path = Path(value)
        if not path.is_file(): continue
        key = os.path.normcase(str(path.resolve()))
        if key not in seen:
            seen.add(key); yield path.resolve()


def python_tag(python):
    try:
        result = subprocess.run([str(python), '-B', '-c', 'import sys;print("%d.%d"%sys.version_info[:2])'],
                                capture_output=True, text=True, timeout=12, env=clean_env())
        tag = result.stdout.strip()
        if result.returncode == 0 and re.fullmatch(r'3\.\d+', tag) and int(tag.split('.')[1]) >= 10:
            return tag
    except (OSError, subprocess.TimeoutExpired): pass
    return None


def dependency_sets(root, config, tag):
    # A local copy wins over stale absolute paths carried over from another host.
    local = root/'.runtime'/('cpu-py'+tag.replace('.', ''))
    candidates = [[str(local)]] if local.is_dir() else []
    for record in records(config):
        if record.get('python_tag') == tag and record.get('paths'):
            if os.environ.get('SBE_PORTABLE_ONLY') == '1' and not all(Path(p).resolve().is_relative_to(root.resolve()) for p in record['paths']): continue
            if all(Path(p).is_dir() for p in record['paths']): candidates.append(record['paths'])
    candidates.append([])
    seen = set()
    for paths in candidates:
        paths = [str(Path(p).resolve()) for p in paths]
        key = tuple(os.path.normcase(p) for p in paths)
        if key not in seen:
            seen.add(key); yield paths


def probe(paths, python=None, profile='layered'):
    python = str(python or sys.executable)
    try:
        return subprocess.run([python, '-B', '-c', HEAVY_CHECK if profile == 'layered' else LIGHT_CHECK,
                               json.dumps(paths)], env=clean_env(), capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=75)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess([python], 2, '', str(exc))


def resolve_runtime(root=None, profile='layered', required=True):
    root = root or skill_root(); config = read_config(root); failures = []
    for python in interpreter_paths(root, config):
        tag = python_tag(python)
        if not tag: continue
        for paths in dependency_sets(root, config, tag):
            if paths and profile == 'layered' and not any((Path(p)/'timm').is_dir() for p in paths):
                failures.append({'python': str(python), 'paths': paths, 'error': 'Incomplete dependency directory (timm missing).'}); continue
            result = probe(paths, python, profile)
            if result.returncode == 0:
                versions = json.loads(result.stdout.splitlines()[-1])
                return {'python': str(python), 'python_tag': tag, 'paths': paths,
                        'versions': versions, 'profile': profile}
            failures.append({'python': str(python), 'paths': paths, 'error': result.stderr[-900:]})
    if required:
        raise ValueError('No compatible existing runtime. No downloads attempted. '
                         'Run launch.ps1 init once (Tsinghua wheels), not pip per image. Diagnostics: '+json.dumps(failures[-4:], ensure_ascii=False))
    return None


def save_runtime(root, runtime):
    folder = root/'.runtime'; folder.mkdir(exist_ok=True)
    previous = [r for r in records(read_config(root)) if r.get('python') and r.get('python_tag')]
    identity = lambda r: (os.path.normcase(r.get('python', '')), tuple(r.get('paths', [])), r.get('profile', 'layered'))
    unique = {identity(r): r for r in previous if identity(r) != identity(runtime)}
    config = {'schema_version': 2, 'selected': runtime, 'runtimes': [runtime, *unique.values()],
              'python_tag': runtime['python_tag'], 'paths': runtime['paths'], 'versions': runtime['versions']}
    temporary = folder/('runtime-'+uuid.uuid4().hex+'.json')
    temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    os.replace(temporary, folder/'runtime.json')


def activate_paths():
    root = skill_root(); tag = '%d.%d' % sys.version_info[:2]
    if os.environ.get('SBE_RUNTIME_CHILD') == '1':
        if os.environ.get('SBE_RUNTIME_TAG') != tag:
            raise ValueError('Child runtime ABI differs from selected dependency paths.')
        paths = json.loads(os.environ.get('SBE_RUNTIME_PATHS', '[]'))
    else:
        paths = next(dependency_sets(root, read_config(root), tag), [])
    sys.path[:0] = [p for p in paths if p not in sys.path]
    return root


def runtime_env(root, runtime):
    env = clean_env()
    env.update(SBE_SKILL_ROOT=str(root), SBE_RUNTIME_CHILD='1',
               SBE_RUNTIME_TAG=runtime['python_tag'], SBE_RUNTIME_PATHS=json.dumps(runtime['paths']),
               SBE_RUNTIME_PROFILE=runtime.get('profile', 'basic'))
    return env


def entrypoint(profile='layered'):
    """Redirect raw python calls BEFORE importing any binary packages."""
    root = skill_root(); tag = '%d.%d' % sys.version_info[:2]
    if os.environ.get('SBE_RUNTIME_CHILD') == '1':
        if os.environ.get('SBE_RUNTIME_TAG') != tag:
            raise ValueError('Selected interpreter changed; refusing binary-package ABI mismatch.')
        sys.path[:0] = json.loads(os.environ.get('SBE_RUNTIME_PATHS', '[]'))
        return root
    runtime = resolve_runtime(root, profile); save_runtime(root, runtime)
    if Path(runtime['python']).resolve() == Path(sys.executable).resolve():
        os.environ.update(SBE_RUNTIME_CHILD='1', SBE_RUNTIME_TAG=runtime['python_tag'],
                          SBE_RUNTIME_PATHS=json.dumps(runtime['paths']),
                          SBE_RUNTIME_PROFILE=runtime.get('profile', 'basic'))
        sys.path[:0] = runtime['paths']; return root
    result = subprocess.run([runtime['python'], '-B', str(Path(sys.argv[0]).resolve()), *sys.argv[1:]],
                            env=runtime_env(root, runtime))
    raise SystemExit(result.returncode)


def dependencies():
    root = activate_paths()
    try: import torch, torchvision, timm, cv2, scipy
    except (ImportError, OSError, RuntimeError) as exc:
        raise ValueError('Use launch.ps1 exec layers.py ... to select the existing runtime; '
                         'do not install packages in an image worker: '+str(exc)) from exc
    return root


def bundle_check(root):
    manifest = json.loads((root/'vendor/MobileSAM/PROVENANCE.json').read_text(encoding='utf-8'))
    weights = root/'vendor/MobileSAM/weights/mobile_sam.pt'
    if hashlib.sha256(weights.read_bytes()).hexdigest() != manifest['checkpoint_sha256']:
        raise ValueError('Bundled MobileSAM checkpoint hash mismatch; restore the bundle without git cloning or downloading a model.')
    return manifest


@contextmanager
def install_lock(root):
    folder = root/'.runtime'; folder.mkdir(exist_ok=True)
    path = folder/'install.lock'; token = uuid.uuid4().hex
    try:
        with path.open('x', encoding='utf-8') as handle: json.dump({'pid': os.getpid(), 'token': token}, handle)
    except FileExistsError as exc:
        raise ValueError('Another coordinator is initializing dependencies. Workers must wait; do not start a second installer or delete install.lock blindly.') from exc
    try: yield
    finally:
        if path.exists() and json.loads(path.read_text(encoding='utf-8')).get('token') == token: path.unlink()


def pip_runner(python, cache):
    """If pip is absent, fetch its wheel once from the same Tsinghua index."""
    result = subprocess.run([str(python), '-B', '-m', 'pip', '--version'], env=clean_env(), capture_output=True, timeout=20)
    if result.returncode == 0: return [str(python), '-B', '-m', 'pip']
    import html.parser
    import urllib.parse
    import urllib.request
    class Links(html.parser.HTMLParser):
        def __init__(self): super().__init__(); self.links = []
        def handle_starttag(self, tag, attrs):
            if tag != 'a': return
            value = dict(attrs).get('href', '')
            name = urllib.parse.unquote(urllib.parse.urlsplit(value).path.rsplit('/', 1)[-1])
            match = re.fullmatch(r'pip-(\d+)\.(\d+)(?:\.(\d+))?-py3-none-any\.whl', name)
            if match: self.links.append((tuple(int(n or 0) for n in match.groups()), value, name))
    with urllib.request.urlopen(INDEX+'/pip/', timeout=45) as response:
        parser = Links(); parser.feed(response.read().decode('utf-8'))
    if not parser.links: raise ValueError('Tsinghua pip wheel index unavailable; no alternate host or source build will be tried.')
    _, url, name = max(parser.links); url = urllib.parse.urljoin(INDEX+'/pip/', url)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' or not (parts.hostname or '').endswith('.tsinghua.edu.cn'):
        raise ValueError('pip wheel link is outside Tsinghua; refusing fallback.')
    expected = urllib.parse.parse_qs(parts.fragment).get('sha256', [None])[0]
    if not expected: raise ValueError('pip wheel index is missing SHA256.')
    cache.mkdir(parents=True, exist_ok=True); wheel = cache/name
    if not wheel.exists() or hashlib.sha256(wheel.read_bytes()).hexdigest() != expected:
        with urllib.request.urlopen(url, timeout=90) as response: data = response.read()
        if hashlib.sha256(data).hexdigest() != expected: raise ValueError('pip wheel SHA256 mismatch.')
        wheel.write_bytes(data)
    import zipfile
    pip_root = cache/('bootstrap-'+name.removesuffix('.whl'))
    if not (pip_root/'pip/__init__.py').is_file():
        pip_root.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(pip_root)
    # Embeddable Python ignores PYTHONPATH. Use a standard-library -c launcher
    # to add this verified pip package, with no get-pip.py or source execution.
    code = "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('pip',run_name='__main__')"
    return [str(python), '-B', '-c', code, str(pip_root)]


def install_runtime(root, run=None):
    existing = resolve_runtime(root, required=False)
    if existing:
        save_runtime(root, existing); return existing, False
    if os.name != 'nt':
        raise ValueError('Fresh mirror-only setup supports Windows x64. Reuse/register a working CPU runtime on this host; no CUDA packages or alternate indexes will be downloaded.')
    with install_lock(root):
        existing = resolve_runtime(root, required=False)
        if existing:
            save_runtime(root, existing); return existing, False
        usable = [p for p in interpreter_paths(root, read_config(root)) if python_tag(p) == '3.12']
        if not usable: raise ValueError('No Python 3.12 for first setup. Run launch.ps1 init to provision portable Python from Tsinghua once.')
        python = usable[0]
        if run:
            run = Path(run).resolve(strict=True)
            marker = json.loads((run/'.solid-background-run.json').read_text(encoding='utf-8'))
            # First setup has no Pillow yet, so importing workspace.py here
            # would fail before pip. Validate the owned scratch with stdlib.
            source = Path(marker['source']).resolve(strict=True)
            token = run.name.removeprefix('solid-background-')
            if (run.parent != source.parent/'.tmp' or not re.fullmatch(r'[0-9a-f]{32}', token)
                or marker.get('schema') != 'solid-background-extractor-run-v1'
                or marker.get('token') != token or Path(marker.get('run', '')).resolve() != run):
                raise ValueError('Initialization scratch ownership marker does not match its source/run.')
            for part in (*reversed(run.parents), run):
                stat = part.lstat()
                if part.is_symlink() or getattr(stat, 'st_file_attributes', 0) & 0x400:
                    raise ValueError('Initialization scratch cannot traverse links/junctions.')
            scratch = run/'runtime-temp'
        else: scratch = root/'.runtime/setup-temp'
        scratch.mkdir(parents=True, exist_ok=True)
        target = root/'.runtime/cpu-py312'
        if target.exists() and any(target.iterdir()):
            raise ValueError('Existing cpu-py312 is incomplete/incompatible and was preserved. Repair/register it; do not repeatedly download into it.')
        target.mkdir(parents=True, exist_ok=True)
        cache = root/'.runtime/pip-cache'; command = pip_runner(python, cache)
        env = clean_env()
        env.update(TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch),
                   PIP_CONFIG_FILE=os.devnull, PIP_INDEX_URL=INDEX, PIP_EXTRA_INDEX_URL='',
                   PIP_FIND_LINKS='', PIP_NO_INPUT='1', PIP_DISABLE_PIP_VERSION_CHECK='1',
                   PIP_CACHE_DIR=str(cache), PIP_ONLY_BINARY=':all:', PIP_DEFAULT_TIMEOUT='60')
        # No CUDA dependency resolution, source builds, git, SAM fetching,
        # alternate index or upgrades; the reusable wheel cache remains shared.
        command += ['install', '--index-url', INDEX, '--only-binary=:all:', '--no-deps',
                    '--retries', '1', '--target', str(target), *PACKAGES]
        subprocess.run(command, env=env, check=True)
        result = probe([str(target)], python)
        if result.returncode:
            raise ValueError('First setup validation failed. Preserve files and report diagnostics; do not reinstall automatically: '+result.stderr[-1800:])
        runtime = {'python': str(python), 'python_tag': '3.12', 'paths': [str(target)],
                   'versions': json.loads(result.stdout.splitlines()[-1]), 'profile': 'layered'}
        save_runtime(root, runtime); return runtime, True


def execute(root, runtime, arguments):
    if arguments and arguments[0] == '--': arguments = arguments[1:]
    if not arguments: raise ValueError('exec requires a script, e.g. exec layers.py render INPUT ...')
    script = Path(arguments[0])
    if not script.is_absolute(): script = root/'scripts'/script
    script = script.resolve(strict=True)
    return subprocess.run([runtime['python'], '-B', str(script), *arguments[1:]], env=runtime_env(root, runtime)).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    for name in ('check', 'ensure', 'install', 'register', 'exec'):
        sub = commands.add_parser(name)
        sub.add_argument('--profile', choices=['layered', 'basic'], default='layered')
        if name == 'install': sub.add_argument('--run', type=Path)
        if name == 'register':
            sub.add_argument('--path', type=Path, action='append', default=[])
            sub.add_argument('--python', type=Path)
        if name == 'exec': sub.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args(); root = skill_root(); bundle = bundle_check(root); installed = False
    if args.action == 'register':
        python = args.python or Path(sys.executable); paths = [str(p.resolve(strict=True)) for p in args.path]
        result = probe(paths, python, args.profile)
        if result.returncode: raise ValueError('Registration rejected: '+result.stderr[-1800:])
        versions = json.loads(result.stdout.splitlines()[-1])
        runtime = {'python': str(python.resolve()), 'python_tag': versions['python_tag'],
                   'paths': paths, 'versions': versions, 'profile': args.profile}
        save_runtime(root, runtime)
    elif args.action == 'install': runtime, installed = install_runtime(root, args.run)
    else:
        runtime = resolve_runtime(root, args.profile)
        if args.action != 'check': save_runtime(root, runtime)
    if args.action == 'exec': return execute(root, runtime, args.arguments)
    print(json.dumps({'ready': True, 'installed': installed, 'network_used': installed,
                      'bundled': True, 'checkpoint_sha256': bundle['checkpoint_sha256'],
                      'runtime': runtime, 'reuse': not installed,
                      'execution_environment': {'SBE_SKILL_ROOT': str(root), 'SBE_RUNTIME_CHILD':'1',
                                                'SBE_RUNTIME_TAG':runtime['python_tag'],
                                                'SBE_RUNTIME_PROFILE':runtime.get('profile', 'basic'),
                                                'SBE_RUNTIME_PATHS':json.dumps(runtime['paths'])}}, ensure_ascii=True, indent=2))
    return 0
