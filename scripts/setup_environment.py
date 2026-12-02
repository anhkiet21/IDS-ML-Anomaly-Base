"""Create or repair this project's local Windows environment without changing pins.

Run with a local CPython 3.12/3.13 x64 interpreter. Environments copied from
another location are retained as .venv.previous before a replacement is created.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
STAMP_NAME = '.project_environment.json'
KERNEL_NAME = 'ids-7-1-ml'
IMPORTS = ('numpy', 'pandas', 'scipy', 'sklearn', 'matplotlib', 'seaborn',
           'joblib', 'pyarrow', 'jupyterlab', 'ipykernel', 'nbclient', 'nbformat', 'torch')
PROBE = r'''
import importlib, importlib.metadata, json, platform, struct, sys
result = dict(executable=sys.executable, prefix=sys.prefix, base_prefix=sys.base_prefix,
              base_executable=getattr(sys, '_base_executable', sys.executable),
              version=list(sys.version_info[:3]), implementation=platform.python_implementation(),
              bits=struct.calcsize('P') * 8, machine=platform.machine(), platform=sys.platform)
if sys.argv[1] == 'full':
    result['versions'] = {d.metadata['Name']: d.version for d in importlib.metadata.distributions()
                          if d.metadata['Name']}
    errors = {}
    for name in json.loads(sys.argv[2]):
        try:
            importlib.import_module(name)
        except Exception as exc:
            errors[name] = type(exc).__name__ + ': ' + str(exc)
    result['import_errors'] = errors
print('__IDS_ENVIRONMENT__' + json.dumps(result))
'''


class EnvironmentSetupError(RuntimeError):
    pass


def _same_path(first, second):
    return os.path.normcase(str(Path(first).resolve())) == os.path.normcase(str(Path(second).resolve()))


def _inside(path, directory):
    try:
        return Path(path).resolve().is_relative_to(Path(directory).resolve())
    except (OSError, ValueError):
        return False


def environment_python(root):
    return Path(root).resolve() / '.venv' / 'Scripts' / 'python.exe'


def _run(command, runner, *, root, capture=False):
    try:
        result = runner([str(item) for item in command], cwd=str(Path(root).resolve()),
                        capture_output=capture, text=True, encoding='utf-8', errors='replace',
                        check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise EnvironmentSetupError(f'Could not run {command[0]}: {exc}') from exc
    if result.returncode:
        detail = ((getattr(result, 'stderr', '') or '') + '\n' +
                  (getattr(result, 'stdout', '') or '')).strip()
        raise EnvironmentSetupError(f'Command failed ({result.returncode}): {command[0]}' +
                                    (f'\n{detail[-3000:]}' if detail else ''))
    return result


def probe_python(python, *, root, runner=subprocess.run, full=True):
    result = _run([python, '-I', '-B', '-X', 'utf8', '-c', PROBE,
                   'full' if full else 'base', json.dumps(IMPORTS)], runner, root=root, capture=True)
    marker = '__IDS_ENVIRONMENT__'
    line = next((line[len(marker):] for line in reversed(result.stdout.splitlines())
                 if line.startswith(marker)), None)
    if line is None:
        raise EnvironmentSetupError(f'Python did not return environment information: {python}')
    try:
        info = json.loads(line)
        if not isinstance(info, dict):
            raise ValueError('Environment information must be an object.')
        return info
    except (json.JSONDecodeError, ValueError) as exc:
        raise EnvironmentSetupError(f'Invalid environment information from {python}') from exc


def interpreter_issues(info):
    problems = []
    if info.get('implementation') != 'CPython':
        problems.append('Use CPython; alternative Python implementations are unsupported.')
    if tuple(info.get('version', [])[:2]) not in {(3, 12), (3, 13)}:
        problems.append('Use Python 3.12 or 3.13 (3.13 is the verified environment).')
    if info.get('bits') != 64:
        problems.append('Use a 64-bit Python interpreter.')
    if str(info.get('machine', '')).lower() not in {'amd64', 'x86_64'}:
        problems.append('Use an x64 Python interpreter; native ARM builds are unsupported by this lock.')
    if info.get('platform') != 'win32':
        problems.append('The pinned environment supports Windows.')
    return problems


def choose_base_python(root, *, current_info=None, runner=subprocess.run):
    """Use a real base interpreter, never a Python inside the environment replaced."""
    root = Path(root).resolve()
    if current_info is None:
        current_info = dict(executable=sys.executable, prefix=sys.prefix, base_prefix=sys.base_prefix,
                            base_executable=getattr(sys, '_base_executable', sys.executable))
    candidates = [current_info.get('base_executable'), current_info.get('executable')]
    failures = []
    seen = set()
    for value in candidates:
        if not value:
            continue
        candidate = Path(value).resolve()
        if str(candidate) in seen or _inside(candidate, root / '.venv'):
            continue
        seen.add(str(candidate))
        try:
            info = probe_python(candidate, root=root, runner=runner, full=False)
            problems = interpreter_issues(info)
            if not _same_path(info['prefix'], info['base_prefix']):
                problems.append('Selected Python is another virtual environment, not its base interpreter.')
            if problems:
                failures.extend(problems)
                continue
            return candidate
        except (EnvironmentSetupError, KeyError) as exc:
            failures.append(str(exc))
    raise EnvironmentSetupError('No supported base Python found. ' + ' '.join(dict.fromkeys(failures)))


def locked_versions(root):
    """Read the existing exact lock without resolving or editing dependencies."""
    path = Path(root).resolve() / 'requirements.txt'
    result = {}
    for number, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(('#', '--')):
            continue
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)==([^\s;]+)', line)
        if not match:
            raise EnvironmentSetupError(f'Expected an exact dependency pin at {path}:{number}')
        name = re.sub(r'[-_.]+', '-', match[1]).lower()
        result[name] = match[2]
    if not result:
        raise EnvironmentSetupError(f'No dependency pins found in {path}')
    return result


def _version_issues(root, info):
    versions = {re.sub(r'[-_.]+', '-', name).lower(): value
                for name, value in info.get('versions', {}).items()}
    problems = []
    for name, expected in locked_versions(root).items():
        actual = versions.get(name)
        if actual != expected:
            problems.append(f'{name}: expected {expected}, found {actual or "not installed"}.')
    return problems


def _dependency_issues(root, info):
    return _version_issues(root, info) + [f'Cannot import {name}: {error}'
                                        for name, error in info.get('import_errors', {}).items()]


def _structure_issues(root, info):
    root = Path(root).resolve()
    env = root / '.venv'
    problems = interpreter_issues(info)
    if not _same_path(info.get('prefix', root), env):
        problems.append('Virtual environment prefix points to another project location.')
    if not _same_path(info.get('executable', root), environment_python(root)):
        problems.append('Virtual environment executable points to another location.')
    if _same_path(info.get('base_prefix', env), env):
        problems.append('This Python is not running as a virtual environment.')
    base_executable = info.get('base_executable')
    if not base_executable or not Path(base_executable).is_file() or _inside(base_executable, env):
        problems.append('Virtual environment base Python is missing or invalid.')
    cfg = env / 'pyvenv.cfg'
    if not cfg.is_file():
        problems.append('Virtual environment is missing pyvenv.cfg.')
    else:
        values = {}
        for line in cfg.read_text(encoding='utf-8').splitlines():
            if '=' in line:
                key, value = line.split('=', 1)
                values[key.strip().lower()] = value.strip()
        command = values.get('command')
        expected = str(env).replace('/', '\\').lower()
        if command and not command.replace('/', '\\').lower().rstrip('"\' ').endswith(expected):
            problems.append('pyvenv.cfg records a copied or moved project environment.')
        recorded_executable = values.get('executable')
        if recorded_executable and base_executable and not _same_path(recorded_executable, base_executable):
            problems.append('pyvenv.cfg records a different base Python.')
    stamp = env / STAMP_NAME
    if stamp.exists():
        try:
            saved = json.loads(stamp.read_text(encoding='utf-8'))
            if not isinstance(saved, dict):
                raise ValueError('Environment stamp must be an object.')
            for key, expected in [('project_root', root), ('python_executable', environment_python(root)),
                                  ('base_executable', base_executable)]:
                if not saved.get(key) or not expected or not _same_path(saved[key], expected):
                    problems.append(f'Environment stamp has a stale {key}.')
        except (OSError, ValueError, TypeError):
            problems.append('Environment stamp is unreadable or invalid.')
    return problems


def _kernel_issues(root):
    path = Path(root).resolve() / '.venv/share/jupyter/kernels' / KERNEL_NAME / 'kernel.json'
    try:
        kernel = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(kernel, dict):
            raise ValueError('Kernel specification must be an object.')
        argv = kernel.get('argv', [])
        if not argv or not _same_path(argv[0], environment_python(root)) or 'ipykernel_launcher' not in argv:
            return ['The Jupyter kernel points to another Python; regenerate the local project kernel.']
    except (OSError, ValueError, TypeError):
        return ['The local project Jupyter kernel is missing or invalid.']
    return []


def check_environment(root=ROOT, *, runner=subprocess.run):
    """Return diagnostics without installing, moving, stamping, or registering."""
    root = Path(root).resolve()
    try:
        info = probe_python(environment_python(root), root=root, runner=runner)
        return _structure_issues(root, info) + _dependency_issues(root, info) + _kernel_issues(root)
    except (EnvironmentSetupError, OSError, ValueError, KeyError) as exc:
        return [str(exc)]


def backup_environment(root):
    """Keep an invalid environment as a sibling backup; never delete it."""
    root = Path(root).resolve()
    env = root / '.venv'
    if not env.exists():
        return None
    if env.resolve().parent != root:
        raise EnvironmentSetupError('Refusing to move an environment outside the project directory.')
    backup = root / '.venv.previous'
    number = 2
    while backup.exists():
        backup = root / f'.venv.previous.{number}'
        number += 1
    if backup.resolve().parent != root:
        raise EnvironmentSetupError('Environment backup must stay inside the project directory.')
    try:
        env.rename(backup)
    except OSError as exc:
        raise EnvironmentSetupError('Cannot back up .venv. Close its notebooks/terminals and retry: ' + str(exc)) from exc
    print(f'Preserved previous environment: {backup}', flush=True)
    return backup


def _register_kernel(root, info, runner):
    python = environment_python(root)
    _run([python, '-B', '-X', 'utf8', '-m', 'ipykernel', 'install', '--sys-prefix',
          '--name', KERNEL_NAME, '--display-name', 'Python (IDS 7.1 ML)'], runner, root=root)
    problems = _kernel_issues(root)
    if problems:
        raise EnvironmentSetupError(' '.join(problems))
    stamp = Path(root).resolve() / '.venv' / STAMP_NAME
    stamp.write_text(json.dumps(dict(project_root=str(Path(root).resolve()),
                                    python_executable=str(python),
                                    base_executable=info['base_executable'],
                                    python_version=info['version']), indent=2) + '\n', encoding='utf-8')


def repair_kernel(root=ROOT, *, runner=subprocess.run):
    """Repair only the local kernel/stamp; never invoke pip or recreate a venv."""
    root = Path(root).resolve()
    info = probe_python(environment_python(root), root=root, runner=runner)
    problems = _structure_issues(root, info) + _dependency_issues(root, info)
    if problems:
        raise EnvironmentSetupError('Kernel-only repair requires a healthy local environment:\n' + '\n'.join(problems))
    _register_kernel(root, info, runner)
    return environment_python(root)


def ensure_environment(root=ROOT, *, runner=subprocess.run, current_info=None):
    root = Path(root).resolve()
    locked_versions(root)
    base = choose_base_python(root, current_info=current_info, runner=runner)
    python = environment_python(root)
    info = None
    structural = []
    if (root / '.venv').exists():
        try:
            info = probe_python(python, root=root, runner=runner)
            structural = _structure_issues(root, info)
            if info.get('import_errors') and not _version_issues(root, info):
                structural.append('Installed dependencies cannot be imported.')
        except (EnvironmentSetupError, OSError, ValueError, KeyError) as exc:
            structural = [str(exc)]
        if structural:
            print('\n'.join(structural), flush=True)
            backup_environment(root)
            info = None
    if not (root / '.venv').exists():
        _run([base, '-B', '-X', 'utf8', '-m', 'venv', root / '.venv'], runner, root=root)
        info = probe_python(python, root=root, runner=runner)
    if info is None:
        info = probe_python(python, root=root, runner=runner)
    if _dependency_issues(root, info):
        print('Installing the exact dependency versions from requirements.txt...', flush=True)
        _run([python, '-B', '-X', 'utf8', '-m', 'pip', 'install', '-r', root / 'requirements.txt'],
             runner, root=root)
        info = probe_python(python, root=root, runner=runner)
    else:
        print('Pinned dependencies are healthy; skipping installation.', flush=True)
    problems = _structure_issues(root, info) + _dependency_issues(root, info)
    if problems:
        raise EnvironmentSetupError('Environment verification failed:\n' + '\n'.join(problems))
    _register_kernel(root, info, runner)
    return python


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true', help='Check the environment without changing it.')
    modes.add_argument('--repair-kernel', action='store_true', help='Repair only the local kernel and environment stamp.')
    parser.add_argument('--root', type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.check:
            problems = check_environment(args.root)
            if problems:
                print('\n'.join(problems), file=sys.stderr)
                return 1
            print('Environment, exact dependencies, and local Jupyter kernel are ready.')
        else:
            python = repair_kernel(args.root) if args.repair_kernel else ensure_environment(args.root)
            print(f'Project Python ready: {python}')
        return 0
    except (EnvironmentSetupError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
