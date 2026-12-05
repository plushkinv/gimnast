"""Immutable, hash-locked Python environments prepared outside request execution.

Only the maintenance process activates an environment. Entry points select it
before importing third-party packages; they never install packages at startup.
This module deliberately depends only on the standard library.
"""
from __future__ import annotations

import email.parser
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import venv
import zipfile


class EnvironmentError(RuntimeError):
    pass


class RuntimeEnvironmentChanged(RuntimeError):
    """The entry point must restart after maintenance restored another environment."""


def require_current_runtime(project_root):
    if os.path.abspath(selected_python(project_root)) != os.path.abspath(sys.executable):
        raise RuntimeEnvironmentChanged('Python environment changed during startup recovery')


_PIN = re.compile(r'([A-Za-z0-9][A-Za-z0-9_.-]*)==([A-Za-z0-9][A-Za-z0-9_.+!-]*)\Z')
_ID = re.compile(r'[a-f0-9]{32}\Z')


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def _sha(path):
    with Path(path).open('rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def pins(requirements):
    normalized = {}
    for requirement in requirements:
        match = _PIN.fullmatch(requirement.strip())
        if match is None:
            raise EnvironmentError('Python dependencies must use exact name==version pins')
        name, version = re.sub(r'[-_.]+', '-', match[1]).lower(), match[2]
        if name in normalized and normalized[name] != version:
            raise EnvironmentError(f'Conflicting Python dependency: {name}')
        normalized[name] = version
    return [f'{name}=={version}' for name, version in sorted(normalized.items())]


def application_requirements(project_root, manifests=()):
    lines = (Path(project_root) / 'requirements.txt').read_text(encoding='utf-8').splitlines()
    requirements = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith('#')]
    for manifest in manifests:
        requirements.extend(manifest.python_dependencies)
    return pins(requirements)


def platform_requirements(project_root):
    """Read retained active manifests without loading extension code or configuration."""
    requirements = application_requirements(project_root)
    database = Path(project_root).resolve() / 'database' / 'gimnast.db'
    if database.is_file():
        connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
        try:
            if connection.execute("SELECT 1 FROM sqlite_master WHERE name='extension_installation_state'").fetchone():
                for (raw,) in connection.execute("SELECT manifest_json FROM extension_installation_state WHERE status IN ('enabled','pending')"):
                    requirements.extend(json.loads(raw).get('python_dependencies', []))
        finally:
            connection.close()
    return pins(requirements)


def _root(project_root):
    root = Path(project_root).resolve() / 'python_runtime'
    if root.is_symlink():
        raise EnvironmentError('Python runtime directory must not be a link')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def _atomic_json(path, value):
    temp = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    try:
        with temp.open('x', encoding='utf-8') as stream:
            stream.write(_json(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        raise EnvironmentError('Invalid Python environment metadata')
    return json.loads(path.read_text(encoding='utf-8'))


def _abi():
    return [platform.python_implementation(), platform.python_version(), sys.platform, platform.machine()]


def _clean_environment(work):
    allowed = ('PATH', 'SystemRoot', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT',
               'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY', 'https_proxy', 'http_proxy', 'no_proxy',
               'SSL_CERT_FILE', 'SSL_CERT_DIR')
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(HOME=str(work), USERPROFILE=str(work), TMPDIR=str(work), TMP=str(work), TEMP=str(work),
               PYTHONNOUSERSITE='1', PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_CONFIG_FILE=os.devnull)
    return env


def _run(arguments, work):
    try:
        result = subprocess.run(arguments, cwd=work, env=_clean_environment(work),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EnvironmentError('Python dependency preparation could not complete') from exc
    if result.returncode:
        # Installer output can contain private indexes or credentials. Never publish it.
        raise EnvironmentError('Python dependency resolution or installation failed')


def _python(directory):
    return directory / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def _directory(project_root, reference):
    identifier = reference.get('environment', '')
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise EnvironmentError('Invalid Python environment identity')
    base = _root(project_root) / 'environments'
    directory = base / identifier
    if base.is_symlink() or directory.is_symlink():
        raise EnvironmentError('Python environment must not be a link')
    return directory


def verify_environment(project_root, reference, *, artifacts=True):
    directory = _directory(project_root, reference)
    manifest = _read(directory / 'environment.json')
    if hashlib.sha256(_json(manifest).encode()).hexdigest() != reference.get('fingerprint'):
        raise EnvironmentError('Python environment fingerprint mismatch')
    if manifest['abi'] != _abi() or not _python(directory).is_file():
        raise EnvironmentError('Python environment requires preparation for this interpreter')
    if artifacts:
        files = {'requirements.lock': manifest['lock_sha256'], **manifest['wheels']}
        for name, digest in files.items():
            path = directory / name
            if Path(name).is_absolute() or '..' in Path(name).parts or path.is_symlink() or not path.is_file() or _sha(path) != digest:
                raise EnvironmentError('Python dependency artifact failed its integrity check')
    return manifest


def prepare_environment(project_root, requirements, *, offline_wheels=None):
    """Resolve all active manifests together; never mutate the currently selected venv."""
    requirements = pins(requirements)
    root = _root(project_root)
    environments = root / 'environments'
    if environments.is_symlink():
        raise EnvironmentError('Python environment directory must not be a link')
    environments.mkdir(mode=0o700, exist_ok=True)
    request = {'requirements': requirements, 'abi': _abi()}
    for directory in sorted(environments.iterdir()):
        if directory.is_symlink() or not (directory / 'environment.json').is_file():
            continue
        manifest = _read(directory / 'environment.json')
        if manifest['requirements'] == requirements and manifest['abi'] == request['abi']:
            reference = {'environment': directory.name, 'fingerprint': hashlib.sha256(_json(manifest).encode()).hexdigest()}
            verify_environment(project_root, reference)
            return reference
    directory = environments / uuid.uuid4().hex
    directory.mkdir(mode=0o700)
    try:
        venv.EnvBuilder(with_pip=True, clear=False).create(directory)
        wheelhouse = directory / 'wheels'
        wheelhouse.mkdir()
        (directory / 'requested.txt').write_text('\n'.join(requirements) + '\n', encoding='utf-8')
        command = [str(_python(directory)), '-m', 'pip', '--isolated', 'wheel', '--disable-pip-version-check',
                   '--wheel-dir', str(wheelhouse), '-r', str(directory / 'requested.txt')]
        if offline_wheels is not None:
            command += ['--no-index', '--find-links', str(Path(offline_wheels).resolve())]
        _run(command, directory)
        packages, hashes, lock = {}, {}, []
        for wheel in sorted(wheelhouse.glob('*.whl')):
            with zipfile.ZipFile(wheel) as archive:
                metadata = [name for name in archive.namelist() if name.endswith('.dist-info/METADATA')]
                if len(metadata) != 1:
                    raise EnvironmentError('Invalid Python wheel metadata')
                record = email.parser.Parser().parsestr(archive.read(metadata[0]).decode('utf-8'))
            pin = pins([f"{record['Name']}=={record['Version']}"])[0]
            name, version = pin.split('==')
            if name in packages:
                raise EnvironmentError('Duplicate Python distribution')
            packages[name] = version
            hashes['wheels/' + wheel.name] = digest = _sha(wheel)
            lock.append(f'{pin} --hash=sha256:{digest}')
        (directory / 'requirements.lock').write_text('\n'.join(sorted(lock)) + '\n', encoding='utf-8')
        _run([str(_python(directory)), '-m', 'pip', '--isolated', 'install', '--disable-pip-version-check',
              '--no-index', '--find-links', str(wheelhouse), '--require-hashes', '--no-deps',
              '-r', str(directory / 'requirements.lock')], directory)
        _run([str(_python(directory)), '-m', 'pip', '--isolated', 'check'], directory)
        manifest = {**request, 'format': 1, 'packages': packages, 'wheels': hashes,
                    'lock_sha256': _sha(directory / 'requirements.lock')}
        _atomic_json(directory / 'environment.json', manifest)
        return {'environment': directory.name, 'fingerprint': hashlib.sha256(_json(manifest).encode()).hexdigest()}
    except BaseException:
        shutil.rmtree(directory)
        raise


def active_environment(project_root):
    path = Path(project_root).resolve() / 'python_runtime' / 'active.json'
    return _read(path) if path.exists() else None


def activate_environment(project_root, reference):
    """Maintenance-only switch. Old immutable environments remain available for rollback."""
    root = _root(project_root)
    if reference is not None:
        verify_environment(project_root, reference)
    bootstrap = root / 'bootstrap.json'
    if not bootstrap.exists():
        _atomic_json(bootstrap, {'python': sys.executable})
    _atomic_json(root / 'active.json', reference)


def selected_python(project_root, reference=None):
    reference = reference if reference is not None else active_environment(project_root)
    if reference is None:
        bootstrap = Path(project_root).resolve() / 'python_runtime' / 'bootstrap.json'
        return _read(bootstrap)['python'] if bootstrap.exists() else sys.executable
    verify_environment(project_root, reference, artifacts=False)
    return str(_python(_directory(project_root, reference)))


def enter_runtime(project_root):
    """Called before third-party imports by the bot and worker entry points."""
    executable = selected_python(project_root)
    if os.path.abspath(executable) != os.path.abspath(sys.executable):
        os.execv(executable, [executable, *sys.argv])


_ACTIVE = object()


def export_environment(project_root, destination, *, reference=_ACTIVE):
    if reference is _ACTIVE:
        reference = active_environment(project_root)
    target = Path(destination)
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    _atomic_json(target / 'active.json', reference)
    if reference is None:
        return
    manifest = verify_environment(project_root, reference)
    directory = _directory(project_root, reference)
    for name in ['environment.json', 'requirements.lock', *manifest['wheels']]:
        output = target / name
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(directory / name, output)


def restore_environment(project_root, source, *, activate=True):
    """Rebuild from verified wheels if an environment is no longer present locally."""
    source = Path(source)
    reference = _read(source / 'active.json')
    if reference is None:
        if activate:
            activate_environment(project_root, None)
        return None
    manifest = _read(source / 'environment.json')
    if hashlib.sha256(_json(manifest).encode()).hexdigest() != reference['fingerprint']:
        raise EnvironmentError('Python backup manifest fingerprint mismatch')
    for name, digest in {'requirements.lock': manifest['lock_sha256'], **manifest['wheels']}.items():
        path = source / name
        if Path(name).is_absolute() or '..' in Path(name).parts or path.is_symlink() or not path.is_file() or _sha(path) != digest:
            raise EnvironmentError('Python backup artifact integrity check failed')
    existing = _directory(project_root, reference)
    if (existing / 'environment.json').is_file() and manifest['abi'] == _abi():
        verify_environment(project_root, reference)
        if activate:
            activate_environment(project_root, reference)
        return reference
    if manifest['abi'] != _abi() or existing.exists():
        raise EnvironmentError('Python backup requires a matching ABI and a vacant environment identity')
    # Rebuild at the same immutable identity. Signed application candidates and
    # extension startup receipts must still refer to the checked dependency set.
    existing.mkdir(mode=0o700, parents=True)
    try:
        venv.EnvBuilder(with_pip=True, clear=False).create(existing)
        for name in ['environment.json', 'requirements.lock', *manifest['wheels']]:
            output = existing / name
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, output)
        _run([str(_python(existing)), '-m', 'pip', '--isolated', 'install', '--disable-pip-version-check',
              '--no-index', '--find-links', str(existing / 'wheels'), '--require-hashes', '--no-deps',
              '-r', str(existing / 'requirements.lock')], existing)
        _run([str(_python(existing)), '-m', 'pip', '--isolated', 'check'], existing)
        verify_environment(project_root, reference)
    except BaseException:
        # _directory rejects links and confines this newly created directory.
        if existing.resolve().parent != (_root(project_root) / 'environments').resolve():
            raise EnvironmentError('Environment cleanup target changed') from None
        shutil.rmtree(existing)
        raise
    if activate:
        activate_environment(project_root, reference)
    return reference


ARCHIVE = 'python-environment.zip'


def backup_local(snapshot, project_root):
    snapshot = Path(snapshot)
    with tempfile.TemporaryDirectory(prefix='.python-backup-', dir=snapshot) as temporary:
        export_environment(project_root, temporary)
        target = snapshot / ARCHIVE
        pending = snapshot / ('.' + ARCHIVE + '.' + uuid.uuid4().hex)
        try:
            with zipfile.ZipFile(pending, 'w', compression=zipfile.ZIP_STORED) as archive:
                for file in sorted(Path(temporary).rglob('*')):
                    if file.is_file():
                        archive.write(file, file.relative_to(temporary).as_posix())
            os.replace(pending, target)
        finally:
            pending.unlink(missing_ok=True)
    return {'file': ARCHIVE, 'sha256': _sha(target), 'size': target.stat().st_size}


def restore_local(snapshot, metadata, project_root):
    archive_path = Path(snapshot) / ARCHIVE
    if metadata.get('file') != ARCHIVE or archive_path.is_symlink() or _sha(archive_path) != metadata.get('sha256'):
        raise EnvironmentError('Python environment archive integrity check failed')
    with tempfile.TemporaryDirectory(prefix='.python-restore-', dir=Path(snapshot)) as temporary:
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            if len(infos) > 2000 or sum(item.file_size for item in infos) > 512 * 1024 * 1024:
                raise EnvironmentError('Python environment archive is too large')
            seen = set()
            for item in infos:
                name = item.filename
                if name in seen or not (name in {'active.json', 'environment.json', 'requirements.lock'} or
                    re.fullmatch(r'wheels/[A-Za-z0-9_.+!-]+\.whl', name)):
                    raise EnvironmentError('Invalid Python environment archive member')
                seen.add(name)
                path = Path(temporary) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('xb') as target, archive.open(item) as source:
                    shutil.copyfileobj(source, target)
        return restore_environment(project_root, temporary)
