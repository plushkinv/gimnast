"""Protected installation snapshots, distinct from portable unsigned projects."""
from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile
import zipfile

from web_tools.editor_files import checked_directory, checked_info, read_regular
from web_tools.package import strict_json
from web_tools.paths import canonical, local_path, publication_lock, relative_name
from web_tools.project import ProjectStore
from web_tools import system_backup

ARCHIVE = 'web-backup.zip'
ROOTS = ('ui_project', 'web_runtime')
RUNTIME_PERSISTENT = {'private', 'secrets', 'identity.json', 'project-state.json', 'dialogs.json', 'revisions', 'candidates'}
MAX_BYTES = 512 * 1024 * 1024
MAX_FILES = 20000


def _hash(path):
    value = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def installation_files(root):
    root = Path(root)
    for name in ROOTS:
        folder = local_path(root, name)
        if not folder.exists():
            continue
        checked_directory(folder)
        for directory, subdirs, filenames in os.walk(folder, followlinks=False):
            parent = Path(directory)
            if name == 'web_runtime' and parent == folder:
                subdirs[:] = [child for child in subdirs if child in RUNTIME_PERSISTENT]
                filenames = [child for child in filenames if child in RUNTIME_PERSISTENT]
            for child in subdirs:
                checked_directory(parent / child)
            for child in filenames:
                source = parent / child
                checked_info(source.lstat())
                yield source, source.relative_to(root).as_posix()


def backup_local(destination, root, *, system=None):
    destination, root = Path(destination), Path(root)
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive_path = local_path(destination, ARCHIVE)
    descriptor, temporary = tempfile.mkstemp(prefix='.web-backup-', dir=destination)
    try:
        with os.fdopen(descriptor, 'w+b') as stream, publication_lock(local_path(root, 'web_runtime')):
            ProjectStore(root).recover()
            inventory, size = {}, 0
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
                system_data = canonical(system_backup.capture(root, system=system))
                inventory[system_backup.ENTRY] = hashlib.sha256(system_data).hexdigest()
                archive.writestr(system_backup.ENTRY, system_data)
                size += len(system_data)
                for source, name in installation_files(root):
                    content = read_regular(root, name, maximum=MAX_BYTES - size)
                    size += len(content)
                    if len(inventory) >= MAX_FILES:
                        raise ValueError('web backup exceeds limits')
                    inventory[name] = hashlib.sha256(content).hexdigest()
                    archive.writestr(name, content)
                archive.writestr('manifest.json', canonical({'format_version': 1, 'files': inventory,
                    'roots': [name for name in ROOTS if local_path(root, name).exists()]}))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, archive_path)
        archive_path.chmod(0o600)
    finally:
        Path(temporary).unlink(missing_ok=True)
    metadata = {'file': ARCHIVE, 'sha256': _hash(archive_path), 'size': archive_path.stat().st_size}
    verify_backup(destination, metadata)
    return metadata


def verify_backup(destination, metadata):
    if not isinstance(metadata, dict) or set(metadata) != {'file', 'sha256', 'size'} or metadata['file'] != ARCHIVE:
        raise ValueError('invalid web backup metadata')
    path = local_path(destination, ARCHIVE)
    checked_info(path.lstat())
    if path.stat().st_size != metadata['size'] or _hash(path) != metadata['sha256']:
        raise ValueError('web backup checksum mismatch')
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if (len(names) != len(set(names)) or len(names) > MAX_FILES + 1
                or sum(entry.file_size for entry in entries) > MAX_BYTES + 4 * 1024 * 1024):
            raise ValueError('invalid web backup limits')
        for entry in entries:
            name = relative_name(entry.filename, hidden=True)
            if ((name not in {'manifest.json', system_backup.ENTRY} and name.split('/')[0] not in ROOTS)
                    or entry.is_dir() or entry.flag_bits & 1
                    or stat.S_IFMT(entry.external_attr >> 16) not in {0, stat.S_IFREG}):
                raise ValueError('invalid web backup member')
        if archive.getinfo('manifest.json').file_size > 4 * 1024 * 1024:
            raise ValueError('web backup manifest exceeds limits')
        manifest = strict_json(archive.read('manifest.json'))
        if (set(manifest) != {'format_version', 'files', 'roots'} or manifest['format_version'] != 1
                or not isinstance(manifest['roots'], list) or not set(manifest['roots']) <= set(ROOTS)
                or set(names) != set(manifest['files']) | {'manifest.json'}):
            raise ValueError('invalid web backup inventory')
        for name, checksum in manifest['files'].items():
            if (name != system_backup.ENTRY and name.split('/')[0] not in manifest['roots']) or hashlib.sha256(archive.read(name)).hexdigest() != checksum:
                raise ValueError('corrupted web backup file')
        system_data = strict_json(archive.read(system_backup.ENTRY))
        system_backup.validate(system_data)
        if system_data:
            settings = strict_json(archive.read('web_runtime/private/settings.json'))
            if settings.get('installation_id') != system_data['instance_id'] or settings.get('proxy_mode') != 'managed-nginx':
                raise ValueError('managed backup differs from installation settings')
        return manifest


def restore_local(destination, metadata, root, *, system=None):
    """Called by stopped maintenance; verify everything before replacing roots."""
    root = Path(root).resolve()
    manifest = verify_backup(destination, metadata)
    backup = local_path(root, 'backup', directory=True)
    with tempfile.TemporaryDirectory(prefix='.web-restore-', dir=backup) as temporary:
        staging = Path(temporary)
        for name in manifest['roots']:
            (staging / 'next' / name).mkdir(parents=True, mode=0o700)
        with zipfile.ZipFile(local_path(destination, ARCHIVE)) as archive:
            system_data = strict_json(archive.read(system_backup.ENTRY))
            for name in manifest['files']:
                if name == system_backup.ENTRY:
                    continue
                target = local_path(staging / 'next', name, hidden=True)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                target.write_bytes(archive.read(name))
                target.chmod(0o600)
        (staging / 'previous').mkdir(mode=0o700)
        moved, installed = [], []
        previous_system = system_backup.capture(root, system=system)
        if previous_system and (not system_data or previous_system['instance_id'] != system_data['instance_id']):
            raise ValueError('restoring this snapshot requires explicit retirement of the current managed proxy')
        restored_system = None
        try:
            restored_system = system_backup.restore(system_data, system=system)
            for name in ROOTS:
                target = local_path(root, name)
                if target.exists():
                    checked_directory(target)
                    target.rename(staging / 'previous' / name)
                    moved.append(name)
                source = staging / 'next' / name
                if source.exists():
                    source.rename(target)
                    installed.append(name)
        except BaseException:
            if restored_system:
                system_backup.restore_checkpoint(restored_system, system=system)
            for name in reversed(installed):
                local_path(root, name).rename(staging / 'next' / name)
            for name in reversed(moved):
                (staging / 'previous' / name).rename(local_path(root, name))
            raise
